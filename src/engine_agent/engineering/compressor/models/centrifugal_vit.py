"""Checkpoint-compatible centrifugal ViT performance surrogate."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

TARGET_COLUMNS = ("IsEff2", "MassOut", "PressRatio")


class PreNorm(nn.Module):
    def __init__(self, dim: int, function: nn.Module) -> None:
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.fn = function

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        return self.fn(self.norm(value))


class FeedForward(nn.Module):
    def __init__(self, dim: int, hidden_dim: int, dropout: float = 0.0) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(dim, hidden_dim),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden_dim, dim),
            nn.Dropout(dropout),
        )

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        return self.net(value)


class Attention(nn.Module):
    def __init__(
        self, dim: int, heads: int = 16, dim_head: int = 64, dropout: float = 0.1
    ) -> None:
        super().__init__()
        inner_dim = dim_head * heads
        self.heads = heads
        self.dim_head = dim_head
        self.scale = dim_head**-0.5
        self.attend = nn.Softmax(dim=-1)
        self.to_qkv = nn.Linear(dim, inner_dim * 3, bias=False)
        self.to_out = (
            nn.Sequential(nn.Linear(inner_dim, dim), nn.Dropout(dropout))
            if not (heads == 1 and dim_head == dim)
            else nn.Identity()
        )

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        batch, tokens, _ = value.shape
        query, key, val = self.to_qkv(value).chunk(3, dim=-1)

        def reshape(item: torch.Tensor) -> torch.Tensor:
            return item.reshape(batch, tokens, self.heads, self.dim_head).transpose(1, 2)

        query, key, val = reshape(query), reshape(key), reshape(val)
        result = self.attend(torch.matmul(query, key.transpose(-1, -2)) * self.scale) @ val
        return self.to_out(result.transpose(1, 2).reshape(batch, tokens, -1))


class Transformer(nn.Module):
    def __init__(
        self,
        dim: int,
        depth: int,
        heads: int,
        dim_head: int,
        mlp_dim: int,
        dropout: float = 0.0,
    ) -> None:
        super().__init__()
        self.layers = nn.ModuleList(
            [
                nn.ModuleList(
                    [
                        PreNorm(dim, Attention(dim, heads, dim_head, dropout)),
                        PreNorm(dim, FeedForward(dim, mlp_dim, dropout)),
                    ]
                )
                for _ in range(depth)
            ]
        )

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        for attention, feed_forward in self.layers:
            value = attention(value) + value
            value = feed_forward(value) + value
        return value


class CentrifugalViT(nn.Module):
    """Exact 22-token architecture stored in ``best_model_in_validation.pth``."""

    def __init__(self, channels: int = 22, config: dict | None = None) -> None:
        super().__init__()
        config = config or {}
        dim = config.get("dim", 512)
        depth = config.get("depth", 7)
        heads = config.get("heads", 6)
        mlp_dim = config.get("mlp_dim", 1024)
        dim_head = config.get("dim_head", 128)
        dropout = config.get("dropout", 0.18277272428646585)
        emb_dropout = config.get("emb_dropout", 0.05668019174404318)
        self.channels = channels
        self.pos_embedding = nn.Parameter(torch.randn(1, channels + 1, dim))
        self.cls_token = nn.Parameter(torch.randn(1, 1, dim))
        self.dropout = nn.Dropout(emb_dropout)
        self.transformer = Transformer(dim, depth, heads, dim_head, mlp_dim, dropout)
        self.to_latent = nn.Identity()
        self.mlp_head = nn.Sequential(nn.LayerNorm(dim), nn.Linear(dim, 3))
        # The misspelling is part of the serialized checkpoint keys.
        self.liear = nn.Linear(1, dim)

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        value = self.liear(value)
        cls = self.cls_token.expand(value.shape[0], -1, -1)
        value = torch.cat((cls, value), dim=1) + self.pos_embedding[:, : value.shape[1] + 1]
        value = self.transformer(self.dropout(value)).mean(dim=1)
        return self.mlp_head(self.to_latent(value))


def load_reference_data(
    reference_path: str | Path, range_path: str | Path
) -> tuple[list[str], np.ndarray, np.ndarray, np.ndarray]:
    ranges = pd.read_csv(range_path)
    required = {"column_name", "lower_bound", "upper_bound"}
    if not required.issubset(ranges.columns):
        raise ValueError(f"range file must contain {sorted(required)}")
    features = ranges["column_name"].astype(str).tolist()
    if len(features) != 22 or len(set(features)) != 22:
        raise ValueError(f"expected 22 unique feature columns, got {len(features)}")
    path = Path(reference_path)
    frame = pd.read_csv(path) if path.suffix.lower() == ".csv" else pd.read_excel(path)
    missing = [name for name in [*features, *TARGET_COLUMNS] if name not in frame.columns]
    if missing:
        raise ValueError(f"predictor reference data is missing columns: {missing}")
    targets = frame[list(TARGET_COLUMNS)].to_numpy(dtype=np.float32)
    lower = ranges["lower_bound"].to_numpy(dtype=np.float32)
    upper = ranges["upper_bound"].to_numpy(dtype=np.float32)
    if not np.isfinite(targets).all() or not np.isfinite(lower).all() or not np.isfinite(upper).all():
        raise ValueError("predictor reference data contains NaN or Inf")
    if np.any(upper <= lower):
        raise ValueError("every feature upper bound must exceed its lower bound")
    return features, targets, lower, upper


def load_centrifugal_vit(
    checkpoint_path: str | Path,
    reference_path: str | Path,
    range_path: str | Path,
    *,
    device: str,
    checkpoint: object,
) -> tuple[CentrifugalViT, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    features, targets, lower, upper = load_reference_data(reference_path, range_path)
    config_path = Path(checkpoint_path).with_name("best_hyperparameters.json")
    if not config_path.is_file():
        raise FileNotFoundError(f"missing predictor configuration: {config_path}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    model = CentrifugalViT(len(features), config).to(device)
    state = checkpoint
    if isinstance(state, dict) and "state_dict" in state:
        state = state["state_dict"]
    model.load_state_dict(state)
    model.eval()
    for parameter in model.parameters():
        parameter.requires_grad_(False)
    return (
        model,
        torch.tensor(lower.tolist(), dtype=torch.float32, device=device),
        torch.tensor((upper - lower).tolist(), dtype=torch.float32, device=device),
        torch.tensor(targets.min(0).tolist(), dtype=torch.float32, device=device),
        torch.tensor(
            np.maximum(targets.max(0) - targets.min(0), 1.0e-12).tolist(),
            dtype=torch.float32,
            device=device,
        ),
    )


__all__ = ["CentrifugalViT", "TARGET_COLUMNS", "load_centrifugal_vit"]
