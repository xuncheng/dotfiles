#!/usr/bin/env python3
"""PreToolUse hook gating git push to protected branches or destructive flags.

Allows normal, unchained pushes to non-main/master branches using a strict
allowlist of safe git and git-push options. Fails closed (requiring user
confirmation) for pushes targeting main/master, force pushes, remote deletions,
multi-ref pushes, unknown/abbreviated flags, env/config overrides, shell
redirections/expansions, or any target branch that cannot be verified.

Supports both Antigravity CLI (--format agy) and Claude Code (--format claude).
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

PROTECTED_BRANCHES = {"main", "master"}

# Strict allowlist of safe `git` global options (before `push`).
SAFE_GIT_GLOBAL_BOOL_FLAGS = {"--no-pager"}

# Strict allowlist of safe `git push` options (no value-taking flags allowed).
SAFE_PUSH_LONG_FLAGS = {
    "--set-upstream",
    "--verbose",
    "--quiet",
    "--dry-run",
    "--ipv4",
    "--ipv6",
    "--porcelain",
    "--progress",
    "--no-progress",
}
SAFE_PUSH_SHORT_FLAGS = {"u", "v", "q", "n", "4", "6"}

# Tokens that separate simple shell commands.
SHELL_SPLIT_OPS = {"&&", "||", ";", "|", "&", "\n"}
# Shell grouping/redirection/keyword tokens that make static analysis unsafe.
UNSAFE_SHELL_TOKENS = {
    "(",
    ")",
    "{",
    "}",
    ">",
    ">>",
    "<",
    "<<",
    "<<<",
    ">&",
    "<&",
    "&>",
    "&>>",
    ">|",
}
SHELL_PREFIX_KEYWORDS = {"!", "then", "do", "else", "elif", "if", "while", "until"}

ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
# Command/process substitution anywhere in a push command cannot be verified.
CMD_SUBST_RE = re.compile(r"`|\$\(|<\(|>\(")
VAR_EXPAND_RE = re.compile(r"\$(?:[A-Za-z_@*?#!0-9]|\{)")
UNSAFE_REF_PREFIXES = ("refs/", "heads/", "tags/", "remotes/")


def lex_shell_command(command: str) -> list[list[str]] | None:
    """Split a shell command into segments, keeping newlines and redirections.

    Returns None on lex failure so callers fail closed.
    """
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>(){}\n")
        # Keep '\n' out of whitespace so newlines split commands just like ';'.
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None

    segments: list[list[str]] = []
    current: list[str] = []
    split_chars = {";", "&", "|", "\n"}
    for tok in tokens:
        if tok and set(tok) <= split_chars:
            if current:
                segments.append(current)
                current = []
        elif tok and any(ch in split_chars for ch in tok) and set(tok) <= (
            split_chars | {"<", ">", "(", ")", "{", "}"}
        ):
            # Mixed punctuation run like `)\n` or `;}`: keep grouping/redir tokens and split on separators.
            buf = ""
            for ch in tok:
                if ch in split_chars:
                    if buf:
                        current.append(buf)
                        buf = ""
                    if current:
                        segments.append(current)
                        current = []
                else:
                    buf += ch
            if buf:
                current.append(buf)
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments


def has_unquoted_var_expansion(command: str) -> bool:
    """Detect `$VAR` / `${VAR}` outside single quotes."""
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if ch == "$" and not in_single:
            if VAR_EXPAND_RE.match(command[i:]):
                return True
        i += 1
    return False


def segment_looks_like_git_push(tokens: list[str]) -> bool:
    """Broad detector so wrapped/aliased/keyworded git push never falls through."""
    saw_git = False
    for tok in tokens:
        base = os.path.basename(tok.lstrip("({!"))
        if base == "git":
            saw_git = True
            continue
        if saw_git and tok == "push":
            return True
        if saw_git and tok.startswith("-c") and "alias." in tok and "push" in tok:
            return True
    return False


def parse_direct_git_push(
    tokens: list[str], base_cwd: str | None
) -> tuple[bool, str | None, list[str], str | None]:
    """Parse a direct `git [-C dir] [--no-pager] push ...` invocation.

    Returns (is_git_push, resolved_repo_dir, push_args, error_reason).
    Any wrapper, env prefix, shell keyword, redirection, or non-allowlisted
    git global option on a git-push command fails closed with an error_reason.
    """
    if not tokens:
        return False, None, [], None

    # Detect redirections or grouping operators attached to a push segment.
    has_unsafe_syntax = any(
        tok in UNSAFE_SHELL_TOKENS
        or (len(tok) > 1 and tok[-1] in "<>" and tok[:-1].isdigit())
        for tok in tokens
    )

    first = tokens[0]
    if ENV_ASSIGN_RE.match(first) or first in SHELL_PREFIX_KEYWORDS or first in (
        "env",
        "command",
        "exec",
        "time",
        "nohup",
        "(",
        "{",
    ):
        if segment_looks_like_git_push(tokens):
            return (
                True,
                None,
                [],
                "git push uses env prefix, shell wrapper, or grouping; verify manually",
            )
        return False, None, [], None

    if os.path.basename(first) != "git":
        if segment_looks_like_git_push(tokens):
            return (
                True,
                None,
                [],
                "git push is invoked through a wrapper command; verify manually",
            )
        return False, None, [], None

    if has_unsafe_syntax:
        if segment_looks_like_git_push(tokens):
            return (
                True,
                None,
                [],
                "git push uses shell redirection or grouping; verify manually",
            )
        return False, None, [], None

    repo_dir = Path(base_cwd) if base_cwd else None
    idx = 1
    disallowed_global: str | None = None

    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            idx += 1
            break
        if not tok.startswith("-"):
            break

        if tok == "-C":
            if idx + 1 >= len(tokens):
                return True, None, [], "incomplete -C option on git command"
            target = Path(os.path.expanduser(tokens[idx + 1]))
            repo_dir = (
                target
                if target.is_absolute() or repo_dir is None
                else repo_dir / target
            )
            idx += 2
            continue
        if tok.startswith("-C") and len(tok) > 2:
            target = Path(os.path.expanduser(tok[2:]))
            repo_dir = (
                target
                if target.is_absolute() or repo_dir is None
                else repo_dir / target
            )
            idx += 1
            continue

        if tok in SAFE_GIT_GLOBAL_BOOL_FLAGS:
            idx += 1
            continue

        # Any other global option (-c, --config-env, --git-dir, --work-tree, etc.)
        # must fail closed if the subcommand is push (or an inline alias for push).
        if disallowed_global is None:
            disallowed_global = tok
        if tok in ("-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"):
            idx += 2
        else:
            idx += 1

    if idx < len(tokens) and tokens[idx] == "push":
        if disallowed_global is not None:
            return (
                True,
                str(repo_dir) if repo_dir else None,
                tokens[idx + 1 :],
                f"git push uses restricted global option '{disallowed_global}'",
            )
        return True, str(repo_dir) if repo_dir else None, tokens[idx + 1 :], None

    # Catch inline alias like `git -c alias.p=push p ...`.
    if disallowed_global is not None and any("alias." in t and "push" in t for t in tokens):
        return (
            True,
            None,
            [],
            "git command defines an inline push alias; verify manually",
        )

    return False, None, [], None


def run_git(repo_dir: str | None, *args: str) -> str | None:
    cmd = ["git"]
    if repo_dir:
        cmd.extend(["-C", repo_dir])
    cmd.extend(args)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout.strip()
    return out or None


def normalize_branch_name(ref: str) -> tuple[str | None, str | None]:
    """Normalize a destination ref to a simple branch name, or return an error."""
    if not ref:
        return None, "empty destination ref"
    if ref.startswith("-"):
        return None, f"flag-like ref '{ref}'"
    if any(ch in ref for ch in ("*", "~", "^", " ", "\t")) or ".." in ref or "@{" in ref:
        return None, f"complex refspec '{ref}'"

    normalized = ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref
    if not normalized:
        return None, f"empty branch name in '{ref}'"

    # Reject non-branch refs and shorthand paths like heads/main or remotes/...
    if normalized.startswith(UNSAFE_REF_PREFIXES):
        return None, f"qualified ref '{ref}'"

    return normalized, None


def is_protected(branch: str) -> bool:
    return branch.lower() in PROTECTED_BRANCHES


def check_repo_push_config(
    repo_dir: str | None, head: str, explicit_remote: str | None
) -> str | None:
    """Fail closed if repo push configuration can push main, tags, or multiple refs."""
    push_default = run_git(repo_dir, "config", "--get", "push.default")
    if push_default and push_default.lower() == "matching":
        return "repo has push.default=matching, which can push protected branches"

    follow_tags = run_git(repo_dir, "config", "--bool", "--get", "push.followTags")
    if follow_tags == "true":
        return "repo has push.followTags=true"

    remote = explicit_remote
    if not remote:
        remote = (
            run_git(repo_dir, "config", "--get", f"branch.{head}.pushRemote")
            or run_git(repo_dir, "config", "--get", "remote.pushDefault")
            or run_git(repo_dir, "config", "--get", f"branch.{head}.remote")
            or "origin"
        )

    mirror = run_git(repo_dir, "config", "--bool", "--get", f"remote.{remote}.mirror")
    if mirror == "true":
        return f"remote '{remote}' has mirror=true"

    custom_push = run_git(repo_dir, "config", "--get-all", f"remote.{remote}.push")
    if custom_push:
        return f"remote '{remote}' defines custom push refspecs in git config"

    return None


def resolve_implicit_target(
    repo_dir: str | None, explicit_remote: str | None = None
) -> str | None:
    """Validate an implicit push (no explicit refspec or HEAD).

    Checks HEAD, repo push config, branch.<head>.merge, and @{push}.
    """
    head = run_git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD")
    if not head or head == "HEAD":
        return "cannot determine current branch (detached HEAD or non-git directory)"
    if is_protected(head):
        return f"current branch is protected branch '{head}'"

    cfg_err = check_repo_push_config(repo_dir, head, explicit_remote)
    if cfg_err:
        return cfg_err

    # Inspect branch.<head>.merge directly so remote names containing '/' still work.
    merge_ref = run_git(repo_dir, "config", "--get", f"branch.{head}.merge")
    if merge_ref:
        merge_branch, err = normalize_branch_name(merge_ref)
        if err:
            return f"upstream merge ref '{merge_ref}' is not a simple branch"
        assert merge_branch is not None
        if is_protected(merge_branch):
            return f"upstream tracking branch is protected branch '{merge_branch}'"

    # Also check @{push} symbolic ref when configured (e.g. triangular workflow).
    push_ref = run_git(repo_dir, "rev-parse", "--symbolic-full-name", "@{push}")
    if push_ref:
        # Format is refs/remotes/<remote>/<branch>; match trailing /main or /master conservatively.
        leaf = push_ref.rsplit("/", 1)[-1]
        if is_protected(leaf):
            return f"push target '{push_ref}' resolves to protected branch '{leaf}'"

    return None


def inspect_push_args(push_args: list[str], repo_dir: str | None) -> str | None:
    """Validate `git push` arguments using a strict allowlist of safe options."""
    positional: list[str] = []
    end_of_opts = False

    for tok in push_args:
        if end_of_opts:
            positional.append(tok)
            continue
        if tok == "--":
            end_of_opts = True
            continue

        if tok.startswith("--"):
            if tok not in SAFE_PUSH_LONG_FLAGS:
                return f"git push uses restricted or unverified option '{tok}'"
            continue

        if tok.startswith("-") and len(tok) > 1:
            flags = tok[1:]
            for ch in flags:
                if ch not in SAFE_PUSH_SHORT_FLAGS:
                    return f"git push uses restricted or unverified option '-{ch}'"
            continue

        positional.append(tok)

    explicit_remote = positional[0] if positional else None
    refspecs = positional[1:]

    if not refspecs:
        return resolve_implicit_target(repo_dir, explicit_remote)

    for spec in refspecs:
        if spec.startswith("+"):
            return f"git push uses force refspec '{spec}'"
        if spec.startswith(":"):
            return f"git push deletes remote ref '{spec}'"

        if ":" in spec:
            src, dst = spec.split(":", 1)
            if not src:
                return f"git push deletes remote ref '{spec}'"
            target_ref = dst
        else:
            target_ref = spec

        if target_ref in ("HEAD", "@"):
            reason = resolve_implicit_target(repo_dir, explicit_remote)
            if reason:
                return reason
            continue

        branch, err = normalize_branch_name(target_ref)
        if err:
            return f"git push targets {err}"
        assert branch is not None
        if is_protected(branch):
            return f"git push targets protected branch '{branch}'"

    return None


def evaluate_command(command: str, cwd: str | None) -> tuple[str, str | None]:
    """Evaluate a shell command.

    Returns one of:
    - ("passthrough", None): command does not invoke git push.
    - ("safe_push", None): single unchained normal git push to non-protected branch.
    - ("safe_chained_push", None): chained command whose git push segments are safe.
    - ("ask", reason): git push requires explicit user confirmation.
    """
    # Fast path only when neither `git` nor quotes/backslashes (which could hide it) appear.
    if "git" not in command and "\\" not in command and "'" not in command and '"' not in command:
        return "passthrough", None

    segments = lex_shell_command(command)
    if segments is None:
        if "push" in command or "git" in command:
            return "ask", "could not parse shell command containing git/push; verify manually"
        return "passthrough", None

    # Detect nested shell invocations like `bash -c 'git push ...'` or `sh -c '...'`.
    for seg in segments:
        if not seg:
            continue
        base = os.path.basename(seg[0])
        if base in ("sh", "bash", "zsh", "dash", "fish") and any(
            "git" in arg and "push" in arg for arg in seg[1:]
        ):
            return "ask", f"git push invoked inside subshell '{base}'; verify manually"

    saw_push = False
    saw_cd_before_push = False

    for seg in segments:
        if not seg:
            continue
        if seg[0] in ("cd", "pushd", "popd") or (
            len(seg) > 1 and seg[0] in ("(", "{") and seg[1] in ("cd", "pushd", "popd")
        ):
            saw_cd_before_push = True
            if not segment_looks_like_git_push(seg):
                continue

        is_push, repo_dir, push_args, parse_err = parse_direct_git_push(seg, cwd)
        if not is_push:
            continue

        saw_push = True
        if parse_err:
            return "ask", parse_err

        if CMD_SUBST_RE.search(command) or has_unquoted_var_expansion(command):
            return (
                "ask",
                "git push command contains shell expansion; target branch cannot be verified statically",
            )

        if saw_cd_before_push:
            return (
                "ask",
                "git push follows directory change (cd/pushd); verify target repo and branch manually",
            )

        reason = inspect_push_args(push_args, repo_dir)
        if reason:
            return "ask", reason

    if not saw_push:
        return "passthrough", None

    if len(segments) > 1:
        return "safe_chained_push", None
    return "safe_push", None


def extract_command(payload: dict, fmt: str) -> str | None:
    if fmt == "agy":
        tool_call = payload.get("toolCall")
        if not isinstance(tool_call, dict):
            return None
        args = tool_call.get("args")
        if not isinstance(args, dict):
            return None
        cmd = args.get("CommandLine")
        return cmd if isinstance(cmd, str) else None

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    cmd = tool_input.get("command")
    return cmd if isinstance(cmd, str) else None


def emit_decision(fmt: str, status: str, reason: str | None) -> None:
    if fmt == "agy":
        if status == "ask":
            print(
                json.dumps(
                    {
                        "decision": "force_ask",
                        "reason": f"Confirmation required: {reason}.",
                    }
                )
            )
        else:
            print(json.dumps({"decision": "allow"}))
        return

    # Claude Code PreToolUse contract: empty object delegates to normal rules.
    if status == "ask":
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "ask",
                        "permissionDecisionReason": f"Confirmation required: {reason}.",
                    }
                }
            )
        )
    elif status == "safe_push":
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "allow",
                        "permissionDecisionReason": "Allowed normal git push to non-main/master branch.",
                    }
                }
            )
        )
    else:
        print("{}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Guard git push commands.")
    parser.add_argument("--format", choices=("agy", "claude"), required=True)
    args = parser.parse_args()

    raw = sys.stdin.read()
    if not raw.strip():
        emit_decision(args.format, "passthrough", None)
        return 0

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        emit_decision(args.format, "ask", "failed to parse hook input")
        return 0

    command = extract_command(payload, args.format)
    if not command:
        emit_decision(args.format, "passthrough", None)
        return 0

    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    status, reason = evaluate_command(command, cwd)
    emit_decision(args.format, status, reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
