# Security

This server runs on your own computer, started by your AI assistant's app. This page says what it can and can't do there, and how that is checked.

## What it can reach
| | |
|---|---|
| Network | Nothing. It opens no port and makes no connection. It talks only to the app that started it |
| Files | Reads the one catalogue file named in the start command, and tries it again on a later question if it couldn't be opened. No tool takes a path or a web address. `--demo` creates a temporary file and deletes it when it stops |
| Programs | Starts none |
| Changes | None. SQLite itself opens the catalogue read-only |

It does run with your user's permissions, like any program you start. What limits it is its code, not a sandbox.

## Who can call it
Only the app that started it, through a private pipe. Someone on your network or the internet has nothing to connect to. The code being public doesn't change that: reading it gives no access to a copy running on your machine.

## What could still go wrong
- **A poisoned package.** The likeliest way in for any Python program. Versions are fixed with hashes in `requirements.txt`, and CI checks them for known vulnerabilities. Install with that file.
- **Instructions hidden in a fund document.** They could mislead the assistant's answer. This server has no action to abuse, but other tools connected to the same chat might, so keep confirmation on for tools that write, send or delete.
- **A malicious change to this repo.** Read a pull request before merging it, above all one from a stranger or one that touches `requirements.txt` or `.github/`. Don't run a stranger's branch on your computer.
- **A catalogue file from someone else.** Build your own. A damaged file is refused (the server says so in the chat, without showing its path), but there's no reason to open one you didn't make.

## How it is checked
`tests/test_security.py` fails if any tool opens a file, connects, or starts a program, and sends junk input looking for crashes. `tests/test_server.py` fails if a tool is added without being listed there. `tests/test_catalogue.py` checks that the database refuses writes.

## Reporting a problem
Please use **Security → Report a vulnerability** on GitHub instead of a public issue.
