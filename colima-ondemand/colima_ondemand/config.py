import json
import re
from dataclasses import dataclass

from .api import Unknown


@dataclass(frozen=True)
class Settings:
    runner_count: int = 3
    runner_prefix: str = "node-"
    gh_path: str = "/opt/homebrew/bin/gh"

    @classmethod
    def load(cls, path):
        try:
            value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            settings = cls(**value)
            if type(settings.runner_count) is not int or settings.runner_count < 1:
                raise ValueError
            if not isinstance(settings.runner_prefix, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", settings.runner_prefix):
                raise ValueError
            if not isinstance(settings.gh_path, str) or not settings.gh_path.startswith("/"):
                raise ValueError
            return settings
        except (OSError, ValueError, TypeError):
            raise Unknown("invalid_config") from None

    @property
    def units(self):
        return tuple("actions.runner.RootToApex-" + ("sample-app-1" if n <= 3 else "sample-app-2")
                     + "." + self.runner_prefix + str(n) + ".service"
                     for n in range(1, self.runner_count + 1))
