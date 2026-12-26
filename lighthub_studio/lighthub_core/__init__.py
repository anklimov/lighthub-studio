"""LightHub device and storage operations, independent of the UI host."""


class StudioError(Exception):
    def __init__(self, message, status=400):
        self.message = message
        self.status = status
        super().__init__(message)
