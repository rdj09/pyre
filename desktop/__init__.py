"""Freyja desktop shell: the Panel workbench in its own window, served from this machine.

``python -m desktop [--project PATH] [--browser] [--port N]`` starts the workbench server
in-process on ``127.0.0.1`` and opens it in a pywebview window (or the default browser when
pywebview or a GUI toolkit is unavailable). ``launcher.py`` holds the logic; ``freyja.spec``
and ``build_windows.ps1`` package it (see ``desktop/README.md``).
"""
