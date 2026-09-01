"""ViT architecture matching the delivered 66-input turbine checkpoint."""

from __future__ import annotations

import torch
from torch import nn


class PreNorm(nn.Module):
    def __init__(self, dim: int, fn: nn.Module):
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.fn = fn

    def forward(self, x):
        return self.fn(self.norm(x))


class FeedForward(nn.Module):
    def __init__(self, dim: int, hidden_dim: int, dropout: float = 0.0):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(dim, hidden_dim),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden_dim, dim),
            nn.Dropout(dropout),
        )

    def forward(self, x):
        return self.net(x)


class Attention(nn.Module):
    def __init__(
        self,
        dim: int,
        heads: int = 16,
        dim_head: int = 64,
        dropout: float = 0.1,
    ):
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

    def forward(self, x):
        batch, tokens, _ = x.shape
        q, k, v = self.to_qkv(x).chunk(3, dim=-1)

        def reshape(value):
            return value.reshape(batch, tokens, self.heads, self.dim_head).transpose(
                1, 2
            )

        q, k, v = reshape(q), reshape(k), reshape(v)
        out = self.attend(torch.matmul(q, k.transpose(-1, -2)) * self.scale) @ v
        return self.to_out(out.transpose(1, 2).reshape(batch, tokens, -1))


class Transformer(nn.Module):
    def __init__(
        self,
        dim: int,
        depth: int,
        heads: int,
        dim_head: int,
        mlp_dim: int,
        dropout: float = 0.0,
    ):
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

    def forward(self, x):
        for attention, feed_forward in self.layers:
            x = attention(x) + x
            x = feed_forward(x) + x
        return x


class ViT(nn.Module):
    """Fixed 66-token regression model used by ``best_model_in_validation.pth``."""

    def __init__(self, channels: int = 66):
        super().__init__()
        dim = 128
        self.channels = channels
        self.pos_embedding = nn.Parameter(torch.randn(1, channels + 1, dim))
        self.cls_token = nn.Parameter(torch.randn(1, 1, dim))
        self.dropout = nn.Dropout(0.05943267603788383)
        self.transformer = Transformer(dim, 7, 10, 128, 1024, 0.12389218135484714)
        self.to_latent = nn.Identity()
        self.mlp_head = nn.Sequential(nn.LayerNorm(dim), nn.Linear(dim, 3))
        # The misspelling is part of the delivered checkpoint key contract.
        self.liear = nn.Linear(1, dim)

    def forward(self, x):
        x = self.liear(x)
        cls = self.cls_token.expand(x.shape[0], -1, -1)
        x = torch.cat((cls, x), dim=1) + self.pos_embedding[:, : x.shape[1] + 1]
        x = self.transformer(self.dropout(x)).mean(dim=1)
        return self.mlp_head(self.to_latent(x))


__all__ = ["ViT"]
