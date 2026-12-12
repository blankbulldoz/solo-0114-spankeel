class Rejected(Exception):
    def __init__(self, code, status=409, **details):
        self.code = code
        self.status = status
        self.details = details
        super().__init__(code)
