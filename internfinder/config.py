"""Typed config loader. Fails loudly on missing/malformed keys; never silently defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.environ.get("INTERNFINDER_CONFIG_DIR", ROOT / "config"))
DATA_DIR = Path(os.environ.get("INTERNFINDER_DATA_DIR", ROOT / "data"))


class ConfigError(Exception):
    pass


def _load(path: Path) -> Any:
    if not path.exists():
        raise ConfigError(f"Config file missing: {path}")
    try:
        with path.open(encoding="utf-8") as f:
            return yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ConfigError(f"Malformed YAML in {path}: {e}") from e


def _req(d: Any, key: str, typ: type | tuple, where: str) -> Any:
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: expected a mapping, got {type(d).__name__}")
    if key not in d:
        raise ConfigError(f"{where}: missing required key '{key}'")
    val = d[key]
    if typ is float and isinstance(val, int):
        val = float(val)
    if not isinstance(val, typ):
        raise ConfigError(f"{where}.{key}: expected {typ}, got {type(val).__name__} ({val!r})")
    return val


def _str_list(d: dict, key: str, where: str) -> list[str]:
    val = _req(d, key, list, where)
    if not all(isinstance(x, str) for x in val):
        raise ConfigError(f"{where}.{key}: all entries must be strings")
    return [x.lower() for x in val]


@dataclass
class HttpConfig:
    timeout_seconds: float
    max_retries: int
    default_min_interval_seconds: float
    per_host_min_interval_seconds: dict[str, float]


@dataclass
class FiltersConfig:
    max_posting_age_days: int
    max_years_experience: int
    allowed_locations: list[str]
    require_intern_signal: bool
    intern_signals: list[str]
    seniority_blocklist: list[str]
    seniority_exempt_if_intern: list[str]
    title_blocklist: list[str]
    company_blocklist_keywords: list[str]
    yc_min_batch_year: int
    team_size_band: list[int]
    target_sectors: list[str]


@dataclass
class WeightsConfig:
    role_family_match: int
    intern_or_trainee: int
    batch_2028_mentioned: int
    under_10_applicants: int
    direct_ats_link: int
    yc_company: int
    posted_within_48h: int
    company_in_targets: int
    sector_match: int
    team_size_in_band: int
    mass_hiring_signal: int
    unpaid: int
    digest_top_threshold: int
    digest_borderline_range: list[int]
    targets: list[str] = field(default_factory=list)
    role_family_bonus: dict[str, int] = field(default_factory=dict)


@dataclass
class WatcherSpec:
    label: str
    url: str
    group: str = ""


@dataclass
class DeliveryConfig:
    email_enabled: bool
    smtp_host: str
    smtp_port: int
    telegram_enabled: bool
    borderline_cap: int
    history_days: int


@dataclass
class Config:
    http: HttpConfig
    fuzzy_title_threshold: int
    sources: dict[str, dict]
    roles: dict[str, list[str]]
    filters: FiltersConfig
    weights: WeightsConfig
    watchers: list[WatcherSpec]
    seed_slugs: dict[str, list]
    config_dir: Path
    data_dir: Path
    delivery: DeliveryConfig | None = None

    def source(self, name: str) -> dict:
        if name not in self.sources:
            raise ConfigError(f"sources.yaml: no section for source '{name}'")
        return self.sources[name]

    def enabled(self, name: str) -> bool:
        return bool(self.sources.get(name, {}).get("enabled", False))


def load_config(config_dir: Path | None = None, data_dir: Path | None = None) -> Config:
    cdir = Path(config_dir or CONFIG_DIR)
    ddir = Path(data_dir or DATA_DIR)

    src = _load(cdir / "sources.yaml")
    h = _req(src, "http", dict, "sources.yaml")
    http = HttpConfig(
        timeout_seconds=_req(h, "timeout_seconds", (int, float), "sources.yaml:http"),
        max_retries=_req(h, "max_retries", int, "sources.yaml:http"),
        default_min_interval_seconds=float(
            _req(h, "default_min_interval_seconds", (int, float), "sources.yaml:http")),
        per_host_min_interval_seconds={
            k: float(v) for k, v in
            _req(h, "per_host_min_interval_seconds", dict, "sources.yaml:http").items()},
    )
    dd = _req(src, "dedupe", dict, "sources.yaml")
    sources = _req(src, "sources", dict, "sources.yaml")
    for name, s in sources.items():
        _req(s, "enabled", bool, f"sources.yaml:sources.{name}")

    dv = _req(src, "delivery", dict, "sources.yaml")
    w = "sources.yaml:delivery"
    em = _req(dv, "email", dict, w)
    delivery = DeliveryConfig(
        email_enabled=_req(em, "enabled", bool, w + ".email"),
        smtp_host=_req(em, "smtp_host", str, w + ".email"),
        smtp_port=_req(em, "smtp_port", int, w + ".email"),
        telegram_enabled=_req(_req(dv, "telegram", dict, w), "enabled", bool, w + ".telegram"),
        borderline_cap=_req(dv, "borderline_cap", int, w),
        history_days=_req(dv, "history_days", int, w),
    )

    roles_raw = _load(cdir / "roles.yaml")
    if not isinstance(roles_raw, dict) or not roles_raw:
        raise ConfigError("roles.yaml: must be a non-empty mapping of family -> keywords")
    roles = {fam: _str_list(roles_raw, fam, "roles.yaml") for fam in roles_raw}

    f = _load(cdir / "filters.yaml")
    w = "filters.yaml"
    filters = FiltersConfig(
        max_posting_age_days=_req(f, "max_posting_age_days", int, w),
        max_years_experience=_req(f, "max_years_experience", int, w),
        allowed_locations=_str_list(f, "allowed_locations", w),
        require_intern_signal=_req(f, "require_intern_signal", bool, w),
        intern_signals=_str_list(f, "intern_signals", w),
        seniority_blocklist=_str_list(f, "seniority_blocklist", w),
        seniority_exempt_if_intern=_str_list(f, "seniority_exempt_if_intern", w),
        title_blocklist=_str_list(f, "title_blocklist", w),
        company_blocklist_keywords=_str_list(f, "company_blocklist_keywords", w),
        yc_min_batch_year=_req(f, "yc_min_batch_year", int, w),
        team_size_band=_req(f, "team_size_band", list, w),
        target_sectors=_str_list(f, "target_sectors", w),
    )

    wt = _load(cdir / "weights.yaml")
    w = "weights.yaml"
    int_keys = [k for k in WeightsConfig.__dataclass_fields__
                if k not in ("digest_borderline_range", "targets", "role_family_bonus")]
    wkw = {k: _req(wt, k, int, w) for k in int_keys}
    rng = _req(wt, "digest_borderline_range", list, w)
    if len(rng) != 2:
        raise ConfigError("weights.yaml.digest_borderline_range: must be [low, high]")
    bonus = wt.get("role_family_bonus") or {}
    if not isinstance(bonus, dict) or not all(isinstance(v, int) for v in bonus.values()):
        raise ConfigError("weights.yaml.role_family_bonus: must map family -> int")
    unknown = set(bonus) - set(roles)
    if unknown:
        raise ConfigError(f"weights.yaml.role_family_bonus: unknown families {sorted(unknown)}"
                          f" (roles.yaml has {sorted(roles)})")
    weights = WeightsConfig(**wkw, digest_borderline_range=rng,
                            targets=[t.lower() for t in (wt.get("targets") or [])],
                            role_family_bonus=bonus)

    wa = _load(cdir / "watchers.yaml")
    watchers = [WatcherSpec(label=_req(x, "label", str, "watchers.yaml"),
                            url=_req(x, "url", str, "watchers.yaml"),
                            group=str(x.get("group") or ""))
                for x in _req(wa, "watchers", list, "watchers.yaml")]

    seeds = _load(cdir / "seeds" / "ats_slugs.yaml") or {}
    if not isinstance(seeds, dict):
        raise ConfigError("seeds/ats_slugs.yaml: must be a mapping of ats -> [slugs]")

    return Config(
        http=http,
        fuzzy_title_threshold=_req(dd, "fuzzy_title_threshold", int, "sources.yaml:dedupe"),
        sources=sources, roles=roles, filters=filters, weights=weights,
        watchers=watchers, seed_slugs={k: list(v or []) for k, v in seeds.items()},
        config_dir=cdir, data_dir=ddir, delivery=delivery,
    )
