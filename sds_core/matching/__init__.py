"""Referencing, company matching and mock record creation.

Pure functions over plain dataclasses, plus an Archive interface with one mock implementation, so another
system can plug in its own archive. Nothing here calls a model and nothing links or merges on its own.
"""
