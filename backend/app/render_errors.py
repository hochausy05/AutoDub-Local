class RenderError(Exception):
    """Stable error code surfaced by local render/audio processing stages."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
