"""Reads the export a person downloaded from Claude or ChatGPT.

A program of its own, started for one import (`run.py`): an export can be several GB and a zip can be made to harm, so
it runs with a memory limit, none of the server's keys, and nothing but the standard library. It gives chats as plain
words, dates and file paths, a line each; the store is the server's to write.
"""
