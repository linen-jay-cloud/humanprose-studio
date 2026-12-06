#!/usr/bin/env python3
"""
Local Dual-Architecture AI-Detection Evaluator for HumanProse Studio.

Combines two independent open-source transformer architectures (plus optional zero-shot
cross-perplexity Binoculars) for 100% offline local evaluation:

1. Vanguard (`ShantanuT01/vanguard-ai-text-detector`, ModernBERT-large):
   High-accuracy binary AI vs human classifier.
2. Tropa-Mini (`wasitaigeneratedcom/tropa-mini-ai-text-detector`, DeBERTa-v3-large):
   4-class classifier (`human / ai / ai_edited / humanized`) that explicitly flags
   paraphraser / AI-humanizer artifacts.
3. Binoculars (`Qwen/Qwen2.5-0.5B` base vs `Qwen/Qwen2.5-0.5B-Instruct`, optional):
   Zero-shot cross-perplexity ratio measuring distance from the RLHF probability ridge.
"""
from __future__ import annotations

import gc
import math
from typing import Iterable

import torch
import torch.nn as nn
from transformers import (
    AutoConfig,
    AutoModel,
    AutoModelForCausalLM,
    AutoModelForSequenceClassification,
    AutoTokenizer,
    PreTrainedModel,
)

from core.hardware import resolve_judge_device


class _TropaAIDetectionModel(PreTrainedModel):
    config_class = AutoConfig
    _tied_weights_keys = []

    @property
    def all_tied_weights_keys(self):
        return {}

    def __init__(self, config):
        super().__init__(config)
        self.model = AutoModel.from_config(config)
        n = getattr(config, "detector_num_labels", 1)
        self.classifier = nn.Linear(config.hidden_size, n)

    def forward(self, input_ids, attention_mask=None, **kwargs):
        out = self.model(input_ids, attention_mask=attention_mask)
        h = out[0]
        mask = attention_mask.unsqueeze(-1).float()
        pooled = (h * mask).sum(1) / mask.sum(1)
        return self.classifier(pooled)


class LocalDetectorJudge:
    """Scores candidate prose on Vanguard + Tropa-Mini (+ optional Binoculars)."""

    def __init__(self, use_binoculars: bool = False, device: str | None = None):
        resolved = resolve_judge_device(device)
        self.device = torch.device(resolved)
        self.use_binoculars = use_binoculars

        def _load_offline_first(loader_cls, repo: str, **kw):
            try:
                return loader_cls.from_pretrained(repo, local_files_only=True, **kw)
            except Exception:
                return loader_cls.from_pretrained(repo, **kw)

        self.v_repo = "ShantanuT01/vanguard-ai-text-detector"
        self.v_tok = _load_offline_first(AutoTokenizer, self.v_repo)
        self.v_mdl = _load_offline_first(
            AutoModelForSequenceClassification, self.v_repo
        ).to(self.device).eval()

        self.t_repo = "wasitaigeneratedcom/tropa-mini-ai-text-detector"
        self.t_tok = _load_offline_first(AutoTokenizer, self.t_repo)
        self.t_mdl = _load_offline_first(
            _TropaAIDetectionModel, self.t_repo
        ).to(self.device).eval()

        self.q_tok = None
        self.q_base = None
        self.q_inst = None
        if use_binoculars:
            q_dtype = torch.float16 if self.device.type in ("cuda", "mps") else torch.float32
            self.q_tok = _load_offline_first(AutoTokenizer, "Qwen/Qwen2.5-0.5B")
            self.q_base = _load_offline_first(
                AutoModelForCausalLM, "Qwen/Qwen2.5-0.5B", dtype=q_dtype
            ).to(self.device).eval()
            self.q_inst = _load_offline_first(
                AutoModelForCausalLM, "Qwen/Qwen2.5-0.5B-Instruct", dtype=q_dtype
            ).to(self.device).eval()

    @torch.inference_mode()
    def score_vanguard(self, text: str) -> float:
        enc = self.v_tok(
            text, return_tensors="pt", truncation=True, max_length=1024
        ).to(self.device)
        logits = self.v_mdl(**enc).logits[0]
        if logits.numel() == 1:
            return float(torch.sigmoid(logits[0]).item())
        return float(torch.softmax(logits, dim=-1)[1].item())

    @torch.inference_mode()
    def score_tropa(self, text: str) -> dict[str, float]:
        enc = self.t_tok(
            text, return_tensors="pt", truncation=True, max_length=768
        ).to(self.device)
        probs = torch.softmax(self.t_mdl(**enc), dim=-1)[0].cpu().tolist()
        return {
            "human": float(probs[0]),
            "ai": float(probs[1]),
            "ai_edited": float(probs[2]),
            "humanized": float(probs[3]),
            "ai_score": float(1.0 - probs[0]),
        }

    @torch.inference_mode()
    def score_binoculars(self, text: str) -> dict[str, float]:
        if not self.use_binoculars or self.q_tok is None:
            return {"bino": 0.0, "fast_z": 0.0, "ppl": 0.0}
        enc = self.q_tok(
            text, return_tensors="pt", truncation=True, max_length=768
        ).to(self.device)
        ids = enc["input_ids"]
        if ids.shape[1] < 12:
            return {"bino": 0.0, "fast_z": 0.0, "ppl": 0.0}
        lb = self.q_base(ids).logits[:, :-1, :].float()
        li = self.q_inst(ids).logits[:, :-1, :].float()
        tgt = ids[:, 1:]

        lpb = torch.log_softmax(lb, dim=-1)
        lpi = torch.log_softmax(li, dim=-1)
        pi = torch.softmax(li, dim=-1)

        nll_b = -lpb.gather(-1, tgt.unsqueeze(-1)).squeeze(-1)[0]
        nll_i = -lpi.gather(-1, tgt.unsqueeze(-1)).squeeze(-1)[0]

        ppl_obs = nll_b.mean().item()
        x_ppl = -(pi * lpb).sum(dim=-1).mean().item()
        bino = ppl_obs / max(x_ppl, 1e-6)

        ll_i = -nll_i
        mu_i = (pi * lpi).sum(dim=-1)[0]
        var_i = (pi * (lpi ** 2)).sum(dim=-1)[0] - (mu_i ** 2)
        z_fast = ((ll_i.sum() - mu_i.sum()) / torch.sqrt(var_i.sum().clamp(min=1e-6))).item()
        ppl_i = math.exp(min(nll_i.mean().item(), 20.0))
        return {"bino": round(bino, 4), "fast_z": round(z_fast, 2), "ppl": round(ppl_i, 2)}

    def score(self, text: str) -> dict[str, float]:
        v_ai = self.score_vanguard(text)
        t = self.score_tropa(text)
        b = self.score_binoculars(text)
        bino_pen = max(0.0, (1.12 - b["bino"]) * 2.0) if b["bino"] > 0 else 0.0
        risk = 0.45 * v_ai + 0.45 * t["ai_score"] + 0.10 * min(1.0, bino_pen)
        return {
            "risk": round(risk, 4),
            "vanguard_ai": round(v_ai, 4),
            "tropa_ai": round(t["ai_score"], 4),
            "tropa_human": round(t["human"], 4),
            "tropa_raw_ai": round(t["ai"], 4),
            "tropa_humanized": round(t["humanized"], 4),
            "bino": b["bino"],
            "fast_z": b["fast_z"],
            "ppl": b["ppl"],
        }

    def score_document_windows(self, sections: Iterable[str]) -> dict:
        secs = [s.strip() for s in sections if s.strip()]
        per_sec = [self.score(s) for s in secs]
        pair_windows = [self.score(secs[i] + "\n\n" + secs[i + 1]) for i in range(len(secs) - 1)]
        full_doc = self.score("\n\n".join(secs))
        return {
            "per_section": per_sec,
            "pair_windows": pair_windows,
            "full_document": full_doc,
        }

    def close(self):
        del self.v_mdl, self.t_mdl, self.q_base, self.q_inst
        gc.collect()
        if self.device.type == "cuda":
            torch.cuda.empty_cache()
        elif self.device.type == "mps":
            torch.mps.empty_cache()
