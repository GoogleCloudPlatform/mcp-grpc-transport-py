"""Runs each example client against its example server."""

import asyncio
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
from types import ModuleType
from unittest import IsolatedAsyncioTestCase

from absl.testing import absltest
import grpc

from tests.helpers import find_free_port

EXAMPLES_DIR = Path(__file__).parent.parent / "examples"

# Example directory -> texts that its client prints.
EXPECTED_OUTPUT: dict[str, list[str]] = {
    "simple_tool": ["- calculate_sum: Add two numbers together.", "Result: 30"],
    "simple_resource": ["Content: Hello from gRPC resource!", "Content: Profile data for user: alice"],
    "prompts_and_completion": ["Completion for 'p': python", "Prompt text: Review this python code."],
    "auth_metadata": ["Without token: Error during CallTool for tool show_tenant", "With token: tenant=acme"],
    "elicitation": ["Server asks: Who should I greet?", "Result: Hello, Ada!"],
}


# The readiness check can start before the server listens. A short reconnect
# backoff keeps the wait short (the gRPC default is one second).
FAST_RECONNECT = [
    ("grpc.initial_reconnect_backoff_ms", 20),
    ("grpc.min_reconnect_backoff_ms", 20),
    ("grpc.max_reconnect_backoff_ms", 100),
]


def _load(example: str, name: str) -> ModuleType:
    path = EXAMPLES_DIR / example / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"examples_{example}_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExamplesTest(absltest.TestCase, IsolatedAsyncioTestCase):

    def test_every_example_directory_has_an_expected_output(self):
        directories = {path.name for path in EXAMPLES_DIR.iterdir() if path.is_dir()}
        self.assertEqual(directories, set(EXPECTED_OUTPUT))

    async def test_each_example_client_runs_against_its_server(self):
        for example, expected_texts in EXPECTED_OUTPUT.items():
            with self.subTest(example=example):
                address = f"localhost:{find_free_port()}"
                output = io.StringIO()
                with redirect_stdout(output):
                    server_task = asyncio.create_task(_load(example, "server").main(address))
                    try:
                        async with grpc.aio.insecure_channel(address, options=FAST_RECONNECT) as channel:
                            await asyncio.wait_for(channel.channel_ready(), timeout=10)
                        await _load(example, "client").main(address)
                    finally:
                        server_task.cancel()
                        await asyncio.gather(server_task, return_exceptions=True)

                for text in expected_texts:
                    self.assertIn(text, output.getvalue())


if __name__ == "__main__":
    absltest.main()
