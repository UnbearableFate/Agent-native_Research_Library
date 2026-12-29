"""Strict operator settings shared by authorization and offline diagnostics."""

from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


Profile = Literal[
    "ordinary-research-survey",
    "deep-research",
    "novelty-check.standard",
    "novelty-check.rigorous",
    "research-prefill",
]
Name = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^\S+$")]


class Target(Strict):
    min_papers: int = Field(ge=0)


class Research(Strict):
    providers: list[Name]
    token_budget: int = Field(gt=0)
    workflows: dict[Profile, Target] = Field(min_length=1)


class Unique(yaml.SafeLoader):
    def construct_object(self, node: Any, deep: bool = False) -> Any:
        try:
            return super().construct_object(node, deep)
        except (ValueError, LookupError, AttributeError):  # "!!int x": the message has the value
            raise yaml.MarkedYAMLError(
                problem="a value does not fit its type", problem_mark=node.start_mark
            ) from None

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        value = super().construct_mapping(node, deep)
        if len(value) != len(node.value):
            raise ValueError("duplicate key")
        return value


def parse(data: bytes) -> dict[str, Any]:
    if len(data) > 65536 or any(
        isinstance(t, (yaml.AliasToken, yaml.AnchorToken)) for t in yaml.scan(data)
    ):
        raise ValueError("invalid configuration")
    value = yaml.load(data, Loader=Unique)  # noqa: S506 - SafeLoader
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("expected mapping")
    return value
