"""FinBERT, the small classifier for news sentiment (ADR 0020).

Needs the `nlp` extra (torch, transformers); importing this module does not, constructing `FinBert`
does, so callers can skip the step when it is not installed. The model is a setting
(`FINBERT_MODEL`, default `ProsusAI/finbert`, licence CC BY-NC-SA 4.0: personal use only). It runs
on the GPU in half precision when there is one, otherwise on the CPU.
"""

from pathlib import Path
from typing import Any

from stockpad.modules.news.sentiment import LABELS, TEXT_VERSION, Label

MAX_TOKENS = 256  # a headline plus three summary sentences fits
# Only what PyTorch needs: the repository also holds TensorFlow, Flax and pickle copies.
_FILES: dict[str, Any] = {"allow_patterns": ["*.json", "*.txt", "*.safetensors"]}


class FinBert:
    def __init__(self, model_name: str, batch_size: int = 256, device: str | None = None) -> None:
        import torch
        from huggingface_hub import snapshot_download
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        # Load from one snapshot so the version names the exact weights: its folder is the commit.
        if Path(model_name).is_dir():
            path, revision = Path(model_name), "local"
        else:
            try:
                path = Path(snapshot_download(model_name, local_files_only=True, **_FILES))
            except Exception:  # not downloaded yet
                path = Path(snapshot_download(model_name, **_FILES))
            revision = path.name[:12]
        self._torch: Any = torch
        self._device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self._tokenizer: Any = AutoTokenizer.from_pretrained(path)
        model: Any = AutoModelForSequenceClassification.from_pretrained(path)
        model = model.to(self._device).eval()
        if self._device == "cuda":
            model = model.half()
        self._model = model
        self._labels = [str(model.config.id2label[i]).lower() for i in range(len(LABELS))]
        if sorted(self._labels) != sorted(LABELS):
            raise ValueError(f"{model_name} labels {self._labels}, expected {LABELS}")
        self._batch = batch_size
        self.version = f"{model_name}@{revision}/{TEXT_VERSION}"

    @property
    def device(self) -> str:
        return self._device

    def classify(self, texts: list[str]) -> list[Label]:
        pos, neg = self._labels.index("positive"), self._labels.index("negative")
        # Batches of similar length: a batch is padded to its longest text, so mixing headlines
        # with three-sentence summaries wastes most of the work.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        out: list[Label | None] = [None] * len(texts)
        with self._torch.inference_mode():
            for i in range(0, len(order), self._batch):
                idx = order[i : i + self._batch]
                batch = self._tokenizer(
                    [texts[j] for j in idx],
                    padding=True,
                    truncation=True,
                    max_length=MAX_TOKENS,
                    return_tensors="pt",
                ).to(self._device)
                probs = self._model(**batch).logits.float().softmax(-1).cpu().tolist()
                for j, p in zip(idx, probs, strict=True):
                    best = max(range(len(p)), key=p.__getitem__)
                    out[j] = Label(self._labels[best], p[pos] - p[neg], p[best])
        return [lab for lab in out if lab is not None]
