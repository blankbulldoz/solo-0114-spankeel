import typing
from typing import Annotated, Literal


class _FieldSpec:
    def __init__(self, default=None, **constraints):
        self.default = default
        self.constraints = constraints


def Field(default=None, **kwargs):
    return _FieldSpec(default, **kwargs)


def ConfigDict(**kwargs):
    return dict(kwargs)


def field_validator(*names):
    def decorator(function):
        function.__validator_fields__ = names
        return classmethod(function)
    return decorator


class BaseModel:
    model_config = {}

    def __init__(self, **data):
        annotations = getattr(self.__class__, '__annotations__', {})
        for name, annotation in annotations.items():
            if name not in data:
                default = getattr(self.__class__, name, None)
                if isinstance(default, _FieldSpec):
                    data[name] = default.default
            setattr(self, name, data.get(name))
        for key, value in data.items():
            setattr(self, key, value)

    def model_dump(self, exclude=None):
        exclude = exclude or set()
        return {key: value for key, value in vars(self).items() if key not in exclude}
