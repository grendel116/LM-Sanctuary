"""
core/comfy_engine/server.py — Headless PromptServer stub for ComfyUI custom nodes.

Also serves as the `server` argument of execution.PromptExecutor (engine_diffusion._forge_glb_inprocess),
which reads client_id / last_node_id / sockets_metadata and calls send_sync / send_progress_text.
"""

class DummyRoutes:
    def post(self, path):
        def decorator(func):
            return func
        return decorator

    def get(self, path):
        def decorator(func):
            return func
        return decorator


class PromptServer:
    instance = None

    def __init__(self):
        self.routes = DummyRoutes()
        self.client_id = None
        self.last_node_id = None
        self.sockets_metadata = {}

    def send_sync(self, event, data, sid=None):
        pass

    def send_progress_text(self, text, node_id, sid=None):
        pass

    def add_on_prompt_handler(self, handler):
        pass


PromptServer.instance = PromptServer()
