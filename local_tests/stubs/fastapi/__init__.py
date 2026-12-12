class Query:
    def __init__(self, default=None, **kwargs):
        self.default = default


class APIRouter:
    def __init__(self, *args, **kwargs):
        self.routes = []

    def _register(self, method, path, **kwargs):
        def decorator(function):
            self.routes.append((method, path, function.__name__))
            return function
        return decorator

    def post(self, path, **kwargs):
        return self._register('POST', path, **kwargs)

    def get(self, path, **kwargs):
        return self._register('GET', path, **kwargs)


class Request:
    pass


class JSONResponse:
    def __init__(self, content, status_code=200):
        self.content = content
        self.status_code = status_code


class FileResponse:
    def __init__(self, path):
        self.path = path


class StaticFiles:
    def __init__(self, *args, **kwargs):
        pass


class FastAPI:
    def __init__(self, *args, **kwargs):
        self.routers = []

    def include_router(self, router):
        self.routers.append(router)

    def mount(self, *args, **kwargs):
        pass

    def exception_handler(self, *args):
        def decorator(function):
            return function
        return decorator

    def get(self, path, **kwargs):
        def decorator(function):
            return function
        return decorator
