"""Behavior-cloning dataset builder for Clash AI viewer sessions.

Reads artifacts/viewer-sessions/<ts>/{frames.jsonl.zst,queue.jsonl} and
emits (state, action) samples at decision ticks.
"""
