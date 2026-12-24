import builtins
import functools
import typing
import typing as t
import typing_extensions
from typing import overload
from typing import overload as ov


@overload
def parse(value: int) -> int: ...


@typing.overload
def parse(value: str) -> str: ...


@typing_extensions.overload
def parse(value: bytes) -> bytes: ...


def parse(value):
    return value


@overload
async def fetch(value: int) -> int: ...


async def fetch(value):
    return value


@ov
def aliased(value: int) -> int: ...


def aliased(value):
    return value


def mark(cls):
    return cls


@mark
@overload
class Gauge:
    @property
    def level(self):
        return 1

    @level.setter
    def level(self, value):
        pass

    @level.getter
    def level(self):
        return 2

    @level.deleter
    def level(self):
        pass

    @builtins.property
    def spelled(self):
        return 3

    @t.overload
    def convert(self, value: int) -> int: ...

    def convert(self, value):
        return value

    @staticmethod
    @overload
    def build(value: int) -> int: ...

    @staticmethod
    def build(value):
        return value

    @functools.cached_property
    def cached(self):
        return 4

    def plain(self):
        return 5


class Stacked:
    @property
    @overload
    def first(self): ...

    @overload
    @property
    def second(self): ...

    @first.setter
    @property
    def first(self, value): ...

    @overload
    @first.getter
    def first(self): ...
