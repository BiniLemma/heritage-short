# make film: build the whole film (each stage skips unchanged work).
# Uses the project venv when it exists, otherwise "python" on PATH.

ifeq ($(OS),Windows_NT)
VENV_PYTHON := .venv/Scripts/python.exe
else
VENV_PYTHON := .venv/bin/python
endif
PYTHON ?= $(if $(wildcard $(VENV_PYTHON)),$(VENV_PYTHON),python)

.PHONY: film
film:
	$(PYTHON) run.py
