"""Keep the descriptions of the corpus pictures, so that evals don't pay for them each time."""

import json
from collections.abc import Callable
from pathlib import Path

from pydantic import SecretStr

from app.llm.caption import Captioner, image_hash
from app.llm.groq import LlmError


class SavedCaptioner(Captioner):
    """Uses saved descriptions. Asks Groq for the missing ones only if that is allowed."""

    def __init__(self, api_key: SecretStr | None, model: str, saved: Path, ask: bool) -> None:
        super().__init__(api_key, model)
        self._path = saved
        self._ask = ask
        everything = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
        self._saved: dict[str, dict[str, str]] = everything

    def describe(self, paths: list[Path], done: Callable[[int, str], None]) -> LlmError | None:
        known = self._saved.setdefault(self.model_name, {})
        missing = []
        for position, path in enumerate(paths):
            caption = known.get(image_hash(path))
            if caption is None:
                missing.append(position)
            else:
                done(position, caption)
        if not missing:
            return None
        if not self._ask:
            return LlmError("no_caption", "No description is saved. Run once with --captions.")

        def keep(number: int, caption: str) -> None:
            position = missing[number]
            known[image_hash(paths[position])] = caption
            text = json.dumps(self._saved, ensure_ascii=False, indent=1, sort_keys=True)
            self._path.write_text(text + "\n", encoding="utf-8", newline="\n")
            done(position, caption)

        return super().describe([paths[position] for position in missing], keep)
