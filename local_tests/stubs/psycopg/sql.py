class Rejected(Exception):
    pass


class OperationalError(Exception):
    pass


class _SQL:
    def __init__(self, text):
        self.text = text

    def format(self, *args):
        rendered = ', '.join(a.text if hasattr(a, 'text') else str(a) for a in args)
        return _SQL(self.text.replace('{}', rendered))

    def join(self, items):
        return _SQL(self.text.join(i.text if hasattr(i, 'text') else str(i) for i in items))


class _Composable:
    def __init__(self, name):
        self.text = name


def SQL(text):
    return _SQL(text)


def Identifier(name):
    return _Composable(name)
