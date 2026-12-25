#!/usr/bin/env python3
"""Launch the Meta Synthetic Data Kit CLI, optionally injecting reasoning_effort.

synthetic-data-kit 0.0.5 does not expose reasoning_effort in its config. When the
REASONING_EFFORT environment variable is set (for example "none"), this launcher
wraps the OpenAI client's chat completion calls so every request carries
reasoning_effort=<value>. Some local reasoning models otherwise spend the
max_tokens budget on reasoning tokens and return empty message content.

Usage: python scripts/sdk_launch.py [synthetic-data-kit args...]
"""
import os
import sys


def install_patch(effort: str) -> None:
    import openai

    targets = []
    try:
        from openai.resources.chat.completions import Completions, AsyncCompletions
        targets = [Completions, AsyncCompletions]
    except ImportError:
        pass
    for cls in targets:
        orig = cls.create

        def make(orig):
            def create(self, *args, **kwargs):
                kwargs.setdefault("reasoning_effort", effort)
                return orig(self, *args, **kwargs)
            return create

        cls.create = make(orig)
    if not targets:
        print(f"[sdk_launch] WARNING: could not patch openai {openai.__version__}; reasoning_effort not injected",
              file=sys.stderr)


def main() -> None:
    effort = os.environ.get("REASONING_EFFORT", "").strip()
    if effort:
        install_patch(effort)
    from synthetic_data_kit.cli import app
    sys.argv = ["synthetic-data-kit"] + sys.argv[1:]
    app()


if __name__ == "__main__":
    main()
