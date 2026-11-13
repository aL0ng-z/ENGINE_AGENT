"""Conditional Flow Matching model used by the centrifugal 22D generator."""

from __future__ import annotations

import math

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F


class SinusoidalTimeEmbedding(nn.Module):
    def __init__(self, dim: int) -> None:
        super().__init__()
        self.dim = dim
        self.mlp = nn.Sequential(
            nn.Linear(dim, dim * 4), nn.GELU(), nn.Linear(dim * 4, dim)
        )

    def forward(self, time: torch.Tensor) -> torch.Tensor:
        half = self.dim // 2
        frequencies = torch.exp(
            -math.log(10000) * torch.arange(half, device=time.device) / half
        )
        embedded = torch.cat(
            [
                torch.cos(time.float().unsqueeze(1) * frequencies),
                torch.sin(time.float().unsqueeze(1) * frequencies),
            ],
            dim=1,
        )
        if embedded.shape[1] < self.dim:
            embedded = F.pad(embedded, (0, 1))
        return self.mlp(embedded)


class FiLMResBlock(nn.Module):
    def __init__(self, dim: int, cond_dim: int, dropout: float) -> None:
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.cond_proj = nn.Linear(cond_dim, dim * 2)
        self.net = nn.Sequential(
            nn.Linear(dim, dim * 4),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(dim * 4, dim),
            nn.Dropout(dropout),
        )

    def forward(self, value: torch.Tensor, condition: torch.Tensor) -> torch.Tensor:
        scale, shift = self.cond_proj(condition).chunk(2, dim=1)
        return value + self.net(self.norm(value) * (1 + scale) + shift)


class ConditionalFlowMatching(nn.Module):
    """Checkpoint-compatible FM-CFG network for 22D centrifugal geometry."""

    def __init__(
        self,
        geom_dim: int,
        cond_dim: int,
        hidden_dim: int = 512,
        n_blocks: int = 5,
        p_uncond: float = 0.1,
        guidance_scale: float = 2.0,
        sampling_steps: int = 200,
        dropout: float = 0.1,
    ) -> None:
        super().__init__()
        self.geom_dim = geom_dim
        self.cond_dim = cond_dim
        self.p_uncond = p_uncond
        self.guidance_scale = guidance_scale
        self.sampling_steps = sampling_steps
        time_dim = min(256, hidden_dim)
        self.time_embed = SinusoidalTimeEmbedding(time_dim)
        self.cond_embed = nn.Sequential(
            nn.Linear(cond_dim, time_dim), nn.GELU(), nn.Linear(time_dim, time_dim)
        )
        self.input_proj = nn.Linear(geom_dim, hidden_dim)
        self.blocks = nn.ModuleList(
            [FiLMResBlock(hidden_dim, time_dim, dropout) for _ in range(n_blocks)]
        )
        self.output_proj = nn.Sequential(
            nn.LayerNorm(hidden_dim), nn.Linear(hidden_dim, geom_dim)
        )

    def velocity(
        self, value: torch.Tensor, time: torch.Tensor, condition: torch.Tensor
    ) -> torch.Tensor:
        hidden = self.input_proj(value)
        embedded = self.time_embed(time) + self.cond_embed(condition)
        for block in self.blocks:
            hidden = block(hidden, embedded)
        return self.output_proj(hidden)

    @torch.no_grad()
    def sample_tensor(
        self,
        condition: np.ndarray | torch.Tensor,
        n_samples: int = 1,
        guidance_scale: float | None = None,
        steps: int | None = None,
        generator: torch.Generator | None = None,
    ) -> torch.Tensor:
        guidance = self.guidance_scale if guidance_scale is None else guidance_scale
        step_count = self.sampling_steps if steps is None else steps
        if n_samples <= 0 or step_count <= 0:
            raise ValueError("n_samples and steps must both be positive")
        device = next(self.parameters()).device
        conditions = torch.as_tensor(condition, dtype=torch.float32, device=device)
        if conditions.ndim == 1:
            conditions = conditions.unsqueeze(0)
        if conditions.ndim != 2 or conditions.shape[1] != self.cond_dim:
            raise ValueError(
                f"condition must have shape (N, {self.cond_dim}), got {tuple(conditions.shape)}"
            )
        condition_count = len(conditions)
        conditions = conditions.repeat_interleave(n_samples, dim=0)
        total = condition_count * n_samples
        value = torch.randn(total, self.geom_dim, device=device, generator=generator)
        dt = 1.0 / step_count
        for step in range(step_count):
            time = torch.full((total,), step * dt, device=device)
            conditional = self.velocity(value, time, conditions)
            unconditional = self.velocity(value, time, torch.zeros_like(conditions))
            value += (unconditional + guidance * (conditional - unconditional)) * dt
        return value.clamp(0, 1).reshape(condition_count, n_samples, self.geom_dim)

    @torch.no_grad()
    def sample(
        self,
        condition: np.ndarray | torch.Tensor,
        n_samples: int = 1,
        guidance_scale: float | None = None,
        steps: int | None = None,
        generator: torch.Generator | None = None,
    ) -> np.ndarray:
        samples = self.sample_tensor(condition, n_samples, guidance_scale, steps, generator)
        if samples.shape[0] != 1:
            raise ValueError("sample accepts one condition")
        return samples[0].cpu().numpy()


__all__ = ["ConditionalFlowMatching"]
