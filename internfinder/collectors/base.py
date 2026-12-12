from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod

from ..config import Config
from ..models import JobPosting


class Collector(ABC):
    name: str = ""

    @abstractmethod
    def collect(self, cfg: Config, db: sqlite3.Connection) -> list[JobPosting]:
        """Return postings. May raise; the orchestrator isolates failures."""
