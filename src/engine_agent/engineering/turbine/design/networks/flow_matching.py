"""Conditional flow-matching network matching the delivered turbine FM-CFG model."""

from __future__ import annotations

import math
from collections.abc import Callable

import torch
import torch.nn.functional as functional
from torch import nn


class SinusoidalTimeEmbedding(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.dim = dim
        self.mlp = nn.Sequential(
            nn.Linear(dim, dim * 4),
            nn.GELU(),
            nn.Linear(dim * 4, dim),
        )

    def forward(self, time):
        half = self.dim // 2
        frequencies = torch.exp(
            -math.log(10000) * torch.arange(half, device=time.device) / half
        )
        embedding = torch.cat(
            [
                torch.cos(time.float().unsqueeze(1) * frequencies),
                torch.sin(time.float().unsqueeze(1) * frequencies),
            ],
            dim=1,
        )
        if embedding.shape[1] < self.dim:
            embedding = functional.pad(embedding, (0, 1))
        return self.mlp(embedding)


class FiLMResBlock(nn.Module):
    def __init__(self, dim: int, condition_dim: int, dropout: float):
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.cond_proj = nn.Linear(condition_dim, dim * 2)
        self.net = nn.Sequential(
            nn.Linear(dim, dim * 4),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(dim * 4, dim),
            nn.Dropout(dropout),
        )

    def forward(self, x, condition):
        scale, shift = self.cond_proj(condition).chunk(2, dim=1)
        return x + self.net(self.norm(x) * (1 + scale) + shift)


class ConditionalFlowMatching(nn.Module):
    def __init__(
        self,
        geometry_dim: int,
        condition_dim: int,
        hidden_dim: int = 512,
        n_blocks: int = 5,
        p_uncond: float = 0.1,
        guidance_scale: float = 2.0,
        sampling_steps: int = 200,
        dropout: float = 0.1,
    ):
        super().__init__()
        self.geometry_dim = geometry_dim
        self.condition_dim = condition_dim
        self.p_uncond = p_uncond
        self.guidance_scale = guidance_scale
        self.sampling_steps = sampling_steps
        time_dim = min(256, hidden_dim)
        self.time_embed = SinusoidalTimeEmbedding(time_dim)
        self.cond_embed = nn.Sequential(
            nn.Linear(condition_dim, time_dim),
            nn.GELU(),
            nn.Linear(time_dim, time_dim),
        )
        self.input_proj = nn.Linear(geometry_dim, hidden_dim)
        self.blocks = nn.ModuleList(
            [FiLMResBlock(hidden_dim, time_dim, dropout) for _ in range(n_blocks)]
        )
        self.output_proj = nn.Sequential(
            nn.LayerNorm(hidden_dim),
            nn.Linear(hidden_dim, geometry_dim),
        )

    def velocity(self, x, time, condition):
        hidden = self.input_proj(x)
        combined = self.time_embed(time) + self.cond_embed(condition)
        for block in self.blocks:
            hidden = block(hidden, combined)
        return self.output_proj(hidden)

    @torch.no_grad()
    def sample_tensor(
        self,
        condition,
        *,
        n_samples: int = 1,
        guidance_scale: float | None = None,
        steps: int | None = None,
        progress_callback: Callable[..., None] | None = None,
        generator: torch.Generator | None = None,
    ):
        guidance = (
            self.guidance_scale if guidance_scale is None else float(guidance_scale)
        )
        step_count = self.sampling_steps if steps is None else int(steps)
        if n_samples < 1 or step_count < 1:
            raise ValueError("n_samples and sampling steps must be positive")
        if not math.isfinite(guidance) or guidance < 0:
            raise ValueError("guidance_scale must be finite and non-negative")
        device = next(self.parameters()).device
        condition_tensor = torch.as_tensor(
            condition,
            dtype=torch.float32,
            device=device,
        )
        if condition_tensor.ndim == 1:
            condition_tensor = condition_tensor.unsqueeze(0)
        if (
            condition_tensor.ndim != 2
            or condition_tensor.shape[1] != self.condition_dim
        ):
            raise ValueError(
                f"condition must have shape (3,) or (N, 3), got {tuple(condition_tensor.shape)}"
            )
        condition_count = len(condition_tensor)
        condition_tensor = condition_tensor.repeat_interleave(n_samples, dim=0)
        total = condition_count * n_samples
        x = torch.randn(total, self.geometry_dim, device=device, generator=generator)
        delta_time = 1.0 / step_count
        report_every = max(1, step_count // 20)
        for step in range(step_count):
            time = torch.full((total,), step * delta_time, device=device)
            conditional_velocity = self.velocity(x, time, condition_tensor)
            null_velocity = self.velocity(x, time, torch.zeros_like(condition_tensor))
            x += (
                null_velocity + guidance * (conditional_velocity - null_velocity)
            ) * delta_time
            done = step + 1
            if progress_callback is not None and (
                done % report_every == 0 or done == step_count
            ):
                try:
                    progress_callback(steps_done=done, steps=step_count)
                except Exception:
                    pass
        return x.clamp(0, 1).reshape(
            condition_count,
            n_samples,
            self.geometry_dim,
        )


__all__ = ["ConditionalFlowMatching"]
