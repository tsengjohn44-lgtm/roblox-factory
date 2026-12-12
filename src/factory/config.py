"""Load coordinator settings from a safe YAML document without running commands."""

import re
from pathlib import Path
from typing import Annotated, Self, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from .models import AgentSpec, BrainVersions, JobType, Tier

type Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
type Count = Annotated[StrictInt, Field(gt=0)]
type Weight = Annotated[float, Field(strict=True, ge=0, le=1)]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, hide_input_in_errors=True)


class AgentConfig(Settings):
    cmd: list[Text] = Field(min_length=2)
    tiers: dict[Tier, Text]
    monthly_cost: float = Field(strict=True, ge=0)
    limit_patterns: list[Text] = Field(min_length=1)

    @field_validator("cmd")
    @classmethod
    def validate_command(cls, cmd: list[str]) -> list[str]:
        if cmd[1:].count("{prompt}") != 1 or cmd[0] == "{prompt}":
            raise ValueError("provide exactly one standalone {prompt} argument")
        return cmd

    @field_validator("tiers")
    @classmethod
    def validate_tiers(cls, tiers: dict[Tier, str]) -> dict[Tier, str]:
        if set(tiers) != set(get_args(Tier.__value__)):
            raise ValueError("all model tiers are required")
        return tiers

    @field_validator("limit_patterns")
    @classmethod
    def validate_patterns(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                if re.compile(pattern).search(""):
                    raise ValueError("limit patterns cannot match empty input")
            except re.error as exc:
                raise ValueError("invalid limit pattern") from exc
        return patterns


class Route(Settings):
    tier: Tier
    agents: list[Text] = Field(min_length=1)


class SensorTrust(Settings):
    claude_statusline: Weight = 0.9
    codex_sessions: Weight = 0.6
    agy_usage: Weight = 0.3


class Config(Settings):
    poll_seconds: Count = 60
    max_parallel_jobs: Count = 2
    timeout_minutes: Count = 45
    max_fix_attempts: StrictInt = Field(default=2, ge=0, le=2)
    safety_margin: float = Field(default=1.5, strict=True, ge=1)
    stale_after_minutes: Count = 30
    default_backoff_minutes: Count = 60
    alpha: Weight = 0.3
    brain: BrainVersions = BrainVersions()
    sensor_trust: SensorTrust = SensorTrust()
    agy_model_group: Text = "Gemini Models"
    agents: dict[Text, AgentConfig]
    routing: dict[JobType, Route]

    @model_validator(mode="after")
    def validate_routes(self) -> Self:
        if set(self.routing) != set(JobType):
            raise ValueError("configure a route for each job type")
        for kind, route in self.routing.items():
            if len(set(route.agents)) != len(route.agents):
                raise ValueError(f"duplicate agents in {kind} route")
            if set(route.agents) - self.agents.keys():
                raise ValueError(f"unknown agents in {kind} route")
        return self

    def agent_spec(self, name: str) -> AgentSpec:
        agent = self.agents[name]
        return AgentSpec(
            name,
            tuple(agent.cmd),
            agent.tiers.copy(),
            tuple(agent.limit_patterns),
            agent.monthly_cost,
        )

    @property
    def monthly_cost(self) -> float:
        return sum(agent.monthly_cost for agent in self.agents.values())


class _UniqueLoader(yaml.SafeLoader):
    """Reject duplicate keys instead of silently overriding a policy or route."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"duplicate YAML key near line {node.start_mark.line + 1}")
        return mapping


def load_config(path: Path | None = None) -> Config:
    """Parse one config file. Validation failures omit raw values from error messages."""
    path = path or Path.home() / ".factory" / "config.yaml"
    try:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueLoader)
    except yaml.YAMLError:
        raise ValueError(f"invalid YAML in {path.name}") from None
    return Config.model_validate(document)
