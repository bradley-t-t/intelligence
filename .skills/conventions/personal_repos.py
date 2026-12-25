#!/usr/bin/env python3
# stand-in until 2027-01-07: skills/conventions/PersonalReposService.py
import os
TARGET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PersonalReposService.py")
if os.path.isfile(TARGET):
    __file__ = TARGET
    with open(TARGET, encoding="utf-8") as code:
        exec(compile(code.read(), TARGET, "exec"), globals())
