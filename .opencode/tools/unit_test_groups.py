"""依功能把受測類別分組，讓一個 PR 只談一個功能。"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Iterable

# 這些套件名稱表示技術分層，看不出是哪個功能。
LAYERS = frozenset(
    """
    adapter adapters api application biz bo business client clients config configuration
    constant constants controller controllers converter converters dao daos domain dto dtos
    entity entities enums exception exceptions facade handler handlers helper helpers impl
    infra infrastructure listener listeners manager managers mapper mappers model models
    persistence po port ports repository repositories rest service services usecase usecases
    util utils validator validators vo web
    """.split()
)
TECHNICAL_PREFIX = re.compile(
    r"(?:(?:Abstract|Base|Default|InMemory|Jdbc|Jpa|Simple)(?=[A-Z])|I(?=[A-Z][a-z]))"
)
FIRST_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[^A-Z]+")
OTHER = "other"


def common_package(classes: Iterable[str]) -> list[str]:
    packages = [name.split(".")[:-1] for name in classes]
    return list(os.path.commonprefix(packages)) if packages else []


def feature_of(target_class: str, root: list[str]) -> tuple[str, bool]:
    """回傳功能名稱，以及它是否只能由類別名稱推得。"""
    *package, simple_name = target_class.split(".")
    for segment in package[len(root):]:
        if segment.lower() not in LAYERS:
            return segment.lower(), False
    stem = TECHNICAL_PREFIX.sub("", simple_name, count=1)
    match = FIRST_WORD.match(stem)
    return (match[0] if match else stem).lower(), True


def group_by_feature(targets: Iterable[str], project_classes: Iterable[str]) -> dict[str, list[str]]:
    """先看套件，再看類別名稱開頭；只靠名稱又沒有同伴的類別放在一起，之後照數量拆。"""
    targets = sorted(targets)
    root = common_package([*project_classes, *targets])
    groups: dict[str, list[str]] = defaultdict(list)
    from_name: dict[str, bool] = {}
    for target in targets:
        feature, guessed = feature_of(target, root)
        groups[feature].append(target)
        from_name[feature] = from_name.get(feature, True) and guessed
    lonely = [name for name, members in groups.items() if from_name[name] and len(members) == 1]
    if len(lonely) > 1:
        moved = sorted(member for name in lonely for member in groups.pop(name))
        groups[OTHER].extend(moved)
    return dict(sorted(groups.items()))


def split(items: list[str], size: int) -> list[list[str]]:
    return [items[start : start + size] for start in range(0, len(items), size)]
