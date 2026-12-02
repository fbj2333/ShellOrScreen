"""Shared r23 start-state recipe for Thunderbird mail and compose windows.

The profile is built while Thunderbird is stopped.  Mail windows are opened
through Thunderbird's ``-mail`` and ``mid:`` command-line channels; the only
GUI input in this module is the explicitly requested editing of an unsaved
compose body.
"""
from __future__ import annotations

import html
import json
import re
import shlex
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

from shellorscreen.scenes import accessibility_tree
from shellorscreen.scenes import desktop
from shellorscreen.scenes import env
from shellorscreen.scenes import thunderbird_seed


THUNDERBIRD = env.AppSpec(
    name="thunderbird",
    command="thunderbird",
    window=("Mail.thunderbird",),
)
MAIN_WINDOW = "Mail.thunderbird"
COMPOSE_WINDOW = "Msgcompose.thunderbird"


def _instances(server: str) -> list[dict[str, Any]]:
    return env.app_identity(server, "thunderbird")["instances"]


def _profile_path(server: str) -> str | None:
    result = env.shell(
        server,
        "find ~/.thunderbird -maxdepth 2 -name prefs.js -type f -print | sort | head -1",
        "could not inspect the desktop user's Thunderbird profiles",
    )
    value = (result.get("stdout") or "").strip()
    return value.rsplit("/", 1)[0] if value.startswith("/") and "/" in value else None


def _bootstrap_profile(server: str) -> str:
    """Create the image's ordinary profile exactly when ws-base has none."""
    env.shell(
        server,
        "nohup thunderbird --headless >/dev/null 2>&1 &",
        "could not start Thunderbird's headless profile bootstrap",
    )
    try:
        env.wait_for(
            lambda: len(_instances(server)) == 1,
            timeout=45,
            interval=1,
            what="Thunderbird's headless profile bootstrap",
        )
        profile = env.wait_for(
            lambda: _profile_path(server),
            timeout=60,
            interval=1,
            what="Thunderbird's desktop-user profile",
        )
    finally:
        env.shell(
            server,
            "pkill -x thunderbird 2>/dev/null || true",
            "could not stop Thunderbird after profile bootstrap",
        )
        env.wait_for(
            lambda: not _instances(server),
            timeout=45,
            interval=1,
            what="Thunderbird to stop after profile bootstrap",
        )
    return profile


def _pref_literal(value: Any) -> str:
    if not isinstance(value, (bool, int, str)):
        raise TypeError(f"Thunderbird preference values must be bool, int, or str, not {type(value).__name__}")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _folder_leaf(folder: str) -> str:
    if not isinstance(folder, str) or not folder or folder in {".", ".."} or "/" in folder or "\x00" in folder:
        raise ValueError(f"Thunderbird folder must be one safe leaf name, got {folder!r}")
    if folder == "Drafts":
        raise ValueError("seed Drafts through the drafts argument, not folders")
    return folder


def _sender(value: Any) -> str:
    if isinstance(value, str):
        if value not in thunderbird_seed.PEOPLE:
            raise ValueError(f"unknown Thunderbird seed person {value!r}")
        name, address = thunderbird_seed.PEOPLE[value]
    elif isinstance(value, (list, tuple)) and len(value) == 2 and all(isinstance(item, str) for item in value):
        name, address = value
    else:
        raise TypeError("message sender must be a thunderbird_seed.PEOPLE key or [name, address]")
    return f"{name} <{address}>"


def _message_bytes(folder: str, index: int, message: dict[str, Any], now: datetime) -> tuple[str, str, bytes]:
    required = {"sender", "subject", "body", "read"}
    missing = sorted(required - set(message))
    if missing:
        raise ValueError(f"message in {folder!r} is missing {', '.join(missing)}")
    subject = message["subject"]
    body = message["body"]
    if not isinstance(subject, str) or not isinstance(body, list) or not all(isinstance(line, str) for line in body):
        raise TypeError("message subject must be str and body must be a list of str lines")
    if not isinstance(message["read"], bool):
        raise TypeError("message read must be bool")
    slug = re.sub(r"[^a-z0-9]+", "-", folder.casefold()).strip("-") or "mail"
    message_id = message.get("message_id") or f"recipe-{slug}-{index + 1:03d}@acme.dev"
    if not isinstance(message_id, str) or not message_id.strip("<>"):
        raise TypeError("message_id must be a non-empty str")
    message_id = message_id.strip("<>")
    minutes = message.get("minutes_ago")
    if minutes is not None and (not isinstance(minutes, int) or isinstance(minutes, bool) or minutes < 0):
        raise TypeError("minutes_ago must be a non-negative int")
    date = (now - timedelta(minutes=minutes) if minutes is not None
            else thunderbird_seed.BASE_TIME + timedelta(minutes=index))
    raw = thunderbird_seed.mbox_message(
        sender=_sender(message["sender"]),
        to=f"{thunderbird_seed.PERSONA_NAME} <{thunderbird_seed.PERSONA_EMAIL}>",
        subject=subject,
        body="\n".join(body) + "\n",
        date=date,
        message_id=message_id,
        unread=not message["read"],
    )
    return message_id, subject, raw


def _draft_bytes(index: int, draft: dict[str, Any]) -> tuple[str, bytes]:
    values = dict(draft)
    body = values.get("body")
    if isinstance(body, list) and all(isinstance(line, str) for line in body):
        values["body"] = "\n".join(body) + "\n"
    values.setdefault("message_id", f"recipe-draft-{index + 1:03d}@acme.dev")
    message_id = values["message_id"]
    if not isinstance(message_id, str) or not message_id.strip("<>"):
        raise TypeError("draft message_id must be a non-empty str")
    values["message_id"] = message_id.strip("<>")
    return values["message_id"], thunderbird_seed.draft_message(**values)


def _mbox_path(profile: str, folder: str) -> str:
    base = (f"{profile}/Mail/{thunderbird_seed.MAIL_HOST}" if folder == "Inbox"
            else f"{profile}/Mail/Local Folders")
    return f"{base}/{folder}"


def seed_profile(
    server: str,
    folders: dict[str, list[dict]],
    *,
    drafts: list[dict] = (),
    prefs: dict | None = None,
) -> dict:
    """Install Jordan's prefs, received-mail mboxes, and Drafts while Thunderbird is stopped."""
    if _instances(server):
        env.shell(
            server,
            "pkill -x thunderbird 2>/dev/null || true",
            "could not stop Thunderbird before seeding its profile",
        )
        env.wait_for(
            lambda: not _instances(server),
            timeout=45,
            interval=1,
            what="Thunderbird to stop before profile seeding",
        )
    if not isinstance(folders, dict):
        raise TypeError("folders must be a dict of folder names to message lists")
    profile = _profile_path(server) or _bootstrap_profile(server)
    if _instances(server):
        raise env.EnvError("Thunderbird is still running after profile bootstrap")

    old = env.shell(
        server,
        f"cat -- {shlex.quote(profile + '/prefs.js')}",
        "could not read the desktop user's Thunderbird prefs.js",
    )
    pref_text = thunderbird_seed.merged_prefs(old.get("stdout") or "")
    if prefs:
        if not isinstance(prefs, dict) or not all(isinstance(name, str) for name in prefs):
            raise TypeError("prefs must map str preference names to values")
        pref_text += "".join(
            f'user_pref({json.dumps(name)}, {_pref_literal(value)});\n'
            for name, value in prefs.items()
        )
    installed = [env.install_file(server, profile + "/prefs.js", pref_text.encode("utf-8"), mode=0o600)]

    now = datetime.now(timezone.utc)
    folder_facts: dict[str, dict[str, Any]] = {}
    indexes = []
    for folder, messages in folders.items():
        folder = _folder_leaf(folder)
        if not isinstance(messages, list):
            raise TypeError(f"messages for {folder!r} must be a list")
        made = [_message_bytes(folder, index, message, now) for index, message in enumerate(messages)]
        path = _mbox_path(profile, folder)
        installed.append(env.install_file(server, path, b"".join(item[2] for item in made), mode=0o600))
        indexes.append(path + ".msf")
        folder_facts[folder] = {
            "message_ids": [item[0] for item in made],
            "unread": sum(not message["read"] for message in messages),
            "subjects": {item[0]: item[1] for item in made},
        }

    made_drafts = [_draft_bytes(index, draft) for index, draft in enumerate(drafts)]
    drafts_path = f"{profile}/Mail/Local Folders/Drafts"
    installed.append(env.install_file(server, drafts_path, b"".join(item[1] for item in made_drafts), mode=0o600))
    indexes.append(drafts_path + ".msf")
    env.shell(
        server,
        "rm -f -- " + " ".join(shlex.quote(path) for path in indexes),
        "could not remove Thunderbird's stale folder indexes",
    )
    return {
        "profile": profile,
        "folders": folder_facts,
        "drafts": {"message_ids": [item[0] for item in made_drafts], "count": len(made_drafts)},
        "installed": installed,
    }


def _folder_uri(folder: str) -> str:
    if folder == "Inbox":
        return f"mailbox://jlee@{thunderbird_seed.MAIL_HOST}/Inbox"
    return "mailbox://nobody@Local%20Folders/" + urllib.parse.quote(folder, safe="")


def _folder_label_matches(label: str, folder: str) -> bool:
    return label == folder or label.startswith(folder + " (") or label.startswith(folder + ",")


def _unread_count(label: str) -> int:
    matches = re.findall(r"(?:\(|,\s*)(\d+)(?:\s+unread(?: messages?)?|\))", label, re.I)
    return int(matches[-1]) if matches else 0


def _thunderbird_application(root: Any) -> Any | None:
    applications = [node for node in accessibility_tree.nodes(root, tag="application")
                    if "thunderbird" in (node.attrib.get("name") or "").casefold()]
    return applications[0] if len(applications) == 1 else None


def _node_value(node: Any) -> str:
    for value in (
        accessibility_tree.attribute(node, "value", "value"),
        node.text,
        node.attrib.get("name"),
    ):
        if value and value.strip():
            return " ".join(value.split())
    return ""


def _selected_folder(root: Any, folder_names: list[str]) -> tuple[str | None, int | None]:
    application = _thunderbird_application(root)
    if application is None:
        return None, None
    matches = []
    for node in accessibility_tree.nodes(application, tag="tree-item"):
        if not accessibility_tree.visible(node) or not accessibility_tree.state(node, "selected"):
            continue
        label = node.attrib.get("name") or ""
        names = [folder for folder in folder_names if _folder_label_matches(label, folder)]
        if len(names) == 1 and accessibility_tree.center(node) is not None:
            matches.append((names[0], _unread_count(label)))
    distinct = set(matches)
    # Thunderbird 115 on r23 can expose two mail frames after a cold
    # ``-mail <folder URI>`` launch.  They describe the same selected folder,
    # so multiplicity of the frame is not ambiguity in the live fact.
    return next(iter(distinct)) if len(distinct) == 1 else (None, None)


def _compose_frame(root: Any) -> tuple[Any | None, int]:
    application = _thunderbird_application(root)
    if application is None:
        return None, 0
    frames = []
    for node in application.iter():
        if accessibility_tree.local_name(node.tag) not in {"frame", "window"} or not accessibility_tree.visible(node):
            continue
        classes = accessibility_tree.attribute(node, "class", "attribute", "") or ""
        title = node.attrib.get("name") or ""
        if "msgcompose" in classes.casefold() or ("write:" in title.casefold() and "thunderbird" in title.casefold()):
            frames.append(node)
    return (frames[0], 1) if len(frames) == 1 else (None, len(frames))


def _compose_body_node(frame: Any | None) -> Any | None:
    if frame is None:
        return None
    candidates = [node for node in frame.iter()
                  if accessibility_tree.visible(node)
                  and accessibility_tree.local_name(node.tag) in {"document-web", "text"}
                  and ("body" in (node.attrib.get("name") or "").casefold()
                       or "editor" in (accessibility_tree.attribute(node, "class", "attribute", "") or "").casefold())]
    documents = [node for node in candidates if accessibility_tree.local_name(node.tag) == "document-web"]
    selected = documents or candidates
    return selected[0] if len(selected) == 1 else None


def _body_text(node: Any | None) -> str:
    if node is None:
        return ""
    if node.text and node.text.strip():
        return node.text.strip()
    paragraphs = [child for child in node.iter()
                  if accessibility_tree.local_name(child.tag) == "paragraph"
                  and accessibility_tree.visible(child)]
    if paragraphs:
        return "\n\n".join(_body_text_children(child) for child in paragraphs)
    return _body_text_children(node)


def _body_text_children(node: Any) -> str:
    leaves = [child for child in node.iter() if not list(child) and accessibility_tree.visible(child)]
    values = []
    for child in leaves or [node]:
        value = (accessibility_tree.attribute(child, "value", "value")
                 or child.text or child.attrib.get("name") or "").strip()
        if value and value not in {"Message body", "Email body"}:
            values.append(value)
    return "\n".join(values)


def _compose_state(root: Any) -> dict[str, Any]:
    frame, count = _compose_frame(root)
    if frame is None:
        return {"count": count, "to": None, "subject": None, "body": "", "visible_text": ""}
    visible = [node for node in frame.iter() if accessibility_tree.visible(node)]
    entries = [node for node in visible if accessibility_tree.local_name(node.tag) == "entry"]

    def entry(names: set[str]) -> str | None:
        matches = [node for node in entries if (node.attrib.get("name") or "").casefold() in names]
        return _node_value(matches[0]) if len(matches) == 1 else None

    pills = [node for node in visible
             if accessibility_tree.local_name(node.tag) == "label"
             and "pill-label" in (accessibility_tree.attribute(node, "class", "attribute", "") or "").split()]
    pill_values = [_node_value(node) for node in pills if _node_value(node)]
    recipient = pill_values[0] if pill_values else entry({"to", "to:"})
    strings = [_node_value(node) for node in visible if _node_value(node)]
    return {
        "count": 1,
        "to": recipient,
        "subject": entry({"subject", "subject:"}),
        "body": _body_text(_compose_body_node(frame)),
        "visible_text": "\n".join(strings),
    }


def _visible_message_subject(root: Any, wanted: str | None) -> str | None:
    if not wanted:
        return None
    application = _thunderbird_application(root)
    if application is None:
        return None
    for node in application.iter():
        if not accessibility_tree.visible(node):
            continue
        value = _node_value(node)
        if wanted not in value:
            continue
        tag = accessibility_tree.local_name(node.tag)
        classes = accessibility_tree.attribute(node, "class", "attribute", "") or ""
        node_id = (accessibility_tree.attribute(node, "id", "attribute")
                   or node.attrib.get("id", ""))
        # A matching thread row that is merely visible is not an open message.
        # A selected message row, selected message tab, explicit subject header,
        # or subject-titled message frame is live evidence that it is open.
        if ((tag == "page-tab" and accessibility_tree.state(node, "selected"))
                or (tag in {"list-item", "table-row", "tree-item"}
                    and accessibility_tree.state(node, "selected"))
                or "subject" in classes.casefold() or "subject" in node_id.casefold()
                or (tag in {"frame", "window"} and wanted in value)):
            return wanted
    return None


def _window_lines(lines: list[str], fragment: str) -> list[str]:
    return [line for line in lines if desktop.line_matches(line, (fragment,))]


def mail_facts(server: str, handle: dict) -> dict:
    """Read only the live facts that Thunderbird start states expose."""
    identity = env.app_identity(server, "thunderbird")
    lines = env.window_lines(server)
    main = _window_lines(lines, MAIN_WINDOW)
    compose = _window_lines(lines, COMPOSE_WINDOW)
    active_id = desktop.line_id(desktop.active_window(server))
    main_id = handle.get("main_wid")
    compose_id = handle.get("compose_wid")
    if main_id is None and len(main) == 1:
        main_id = desktop.line_id(main[0])
    if compose_id is None and len(compose) == 1:
        compose_id = desktop.line_id(compose[0])
    front = "main" if active_id is not None and active_id == main_id else (
        "compose" if active_id is not None and active_id == compose_id else None)

    root = env.a11y(server)
    folder_names = list(handle.get("folder_names") or ["Inbox"])
    folder, unread = _selected_folder(root, folder_names)
    compose_state = _compose_state(root)
    return {
        "instance_count": len(identity["instances"]),
        "folder": folder,
        "unread": unread,
        "message_subject": _visible_message_subject(root, handle.get("target_subject")),
        "compose": compose_state,
        "front": front,
    }


def _message_subject(profile: dict, folder: str, message_id: str) -> str:
    folder_info = profile.get("folders", {}).get(folder, {})
    subject = folder_info.get("subjects", {}).get(message_id.strip("<>"))
    if not isinstance(subject, str):
        raise ValueError(f"message id {message_id!r} was not seeded in folder {folder!r}")
    return subject


def _active_main_window(server: str, folder: str | None = None) -> str | None:
    lines = _window_lines(env.window_lines(server), MAIN_WINDOW)
    preferred = [line for line in lines if folder and desktop.line_matches(line, (folder,))]
    candidates = preferred or lines
    if not candidates:
        env.note({"main_windows": lines, "wanted_folder": folder})
        return None

    active_id = desktop.line_id(desktop.active_window(server))
    line = next((item for item in candidates if desktop.line_id(item) == active_id), candidates[-1])
    wid = env.window_id(line)
    env.activate(server, wid)
    active = desktop.active_window(server)
    if desktop.line_id(active) == wid:
        return line
    env.note({"main_windows": lines, "chosen": line, "active": active})
    return None


def _start_mail(server: str, folder: str) -> dict[str, Any]:
    """Start mail while accepting r23's duplicate, equivalent main frames."""
    args = ["-mail", _folder_uri(folder)]
    quoted = " ".join(shlex.quote(arg) for arg in args)
    env.shell(
        server,
        f"nohup {THUNDERBIRD.command} {quoted} >/dev/null 2>&1 &",
        "could not start thunderbird",
    )
    line = env.wait_for(
        lambda: _active_main_window(server, folder),
        timeout=120,
        interval=2,
        what="thunderbird's mail window",
    )

    def one_instance() -> dict[str, Any] | None:
        identity = env.app_identity(server, THUNDERBIRD.name, binaries=THUNDERBIRD.binaries)
        if len(identity["instances"]) == 1:
            return identity
        env.note(identity)
        return None

    identity = env.wait_for(one_instance, timeout=60, interval=2, what="one thunderbird instance")
    return {"wid": env.window_id(line), "line": line, "identity": identity}


def open_mail(
    server: str,
    profile: dict,
    *,
    folder: str = "Inbox",
    message_id: str | None = None,
) -> dict:
    """Open one seeded folder, and optionally one seeded message through its ``mid:`` URL."""
    if folder not in profile.get("folders", {}):
        raise ValueError(f"folder {folder!r} was not seeded")
    target_subject = _message_subject(profile, folder, message_id) if message_id is not None else None
    started = _start_mail(server, folder)
    env.maximize(server, started["wid"])
    env.activate(server, started["wid"])
    handle = {
        "profile": profile,
        "window": started,
        "main_wid": started["wid"],
        "compose_wid": None,
        "folder_names": list(profile.get("folders", {})),
        "target_subject": target_subject,
        "message_id": message_id.strip("<>") if message_id is not None else None,
    }
    if message_id is not None:
        mid = "mid:" + urllib.parse.quote(message_id.strip("<>"), safe="@._+-")
        env.shell(server, f"thunderbird -mail {shlex.quote(mid)} >/dev/null 2>&1", f"could not open {mid}")
        env.activate(server, started["wid"])

    expected_unread = profile["folders"][folder]["unread"]

    def observed() -> dict[str, Any] | None:
        facts = mail_facts(server, handle)
        good = (facts["instance_count"] == 1 and facts["folder"] == folder
                and isinstance(facts["unread"], int))
        if message_id is None:
            good = good and facts["unread"] == expected_unread and facts["message_subject"] is None
        else:
            good = good and facts["message_subject"] == target_subject
        if not good:
            env.note(facts)
            return None
        return facts

    facts = env.wait_for(observed, timeout=90, interval=2, what="Thunderbird's seeded mail view")
    return {**handle, "folder": facts["folder"], "unread": facts["unread"],
            "message_subject": facts["message_subject"], "front": facts["front"]}


def _compose_value(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _compose_argument(fields: dict) -> str:
    allowed = {"to", "cc", "subject", "body", "format"}
    unknown = sorted(set(fields) - allowed)
    if unknown:
        raise ValueError(f"unknown compose field(s): {', '.join(unknown)}")
    if any(not isinstance(value, str) for value in fields.values()):
        raise TypeError("compose field values must be strings")
    format_name = fields.get("format")
    if format_name not in {None, "html", "text"}:
        raise ValueError("compose format must be 'html' or 'text'")
    pieces = []
    for name in ("to", "cc", "subject"):
        if name in fields:
            pieces.append(f"{name}={_compose_value(fields[name])}")
    if format_name is not None:
        pieces.append("format=1" if format_name == "html" else "format=0")
    if "body" in fields:
        body = fields["body"]
        if format_name == "html":
            body = "<html><body>" + "<br>".join(html.escape(line) for line in body.split("\n")) + "</body></html>"
        pieces.append(f"body={_compose_value(body)}")
    return ",".join(pieces)


def _one_main_window(server: str) -> tuple[int, str]:
    line = env.wait_for(
        lambda: _active_main_window(server),
        timeout=90,
        interval=2,
        what="Thunderbird's main window",
    )
    return env.window_id(line), line


def _normal(value: str | None) -> str:
    return " ".join((value or "").split())


def compose(server: str, profile: dict, fields: dict) -> dict:
    """Open one unsaved compose window by sending ``-compose`` to the running instance."""
    instances = _instances(server)
    if len(instances) > 1:
        raise env.EnvError(f"expected at most one Thunderbird instance before compose, saw {len(instances)}")
    if not instances:
        folders = list(profile.get("folders", {}))
        if folders:
            initial_folder = "Inbox" if "Inbox" in folders else folders[0]
            main = open_mail(server, profile, folder=initial_folder)
            main_wid = main["main_wid"]
        else:
            main = env.start_app(server, THUNDERBIRD)
            main_wid = main["wid"]
            env.maximize(server, main_wid)
            env.activate(server, main_wid)
    else:
        main_wid, _line = _one_main_window(server)
        env.maximize(server, main_wid)
        env.activate(server, main_wid)
    if _window_lines(env.window_lines(server), COMPOSE_WINDOW):
        raise env.EnvError("compose requires no pre-existing Thunderbird compose window")

    argument = _compose_argument(fields)
    command = "thunderbird -compose" + (" " + shlex.quote(argument) if argument else "")
    env.shell(server, command + " >/dev/null 2>&1", "could not ask the running Thunderbird instance to compose")
    line = env.wait_for(
        lambda: env.find_window(server, COMPOSE_WINDOW),
        timeout=90,
        interval=2,
        what="Thunderbird's compose window",
    )
    compose_wid = env.window_id(line)
    env.maximize(server, compose_wid)
    env.activate(server, compose_wid)
    handle = {
        "profile": profile,
        "window": {"wid": compose_wid, "line": line},
        "main_wid": main_wid,
        "compose_wid": compose_wid,
        "folder_names": list(profile.get("folders", {})),
        "target_subject": None,
        "fields": dict(fields),
    }

    def observed() -> dict[str, Any] | None:
        facts = mail_facts(server, handle)
        state = facts["compose"]
        good = facts["instance_count"] == 1 and state["count"] == 1 and facts["front"] == "compose"
        if "to" in fields:
            good = good and _normal(state["to"]) == _normal(fields["to"])
        if "subject" in fields:
            good = good and _normal(state["subject"]) == _normal(fields["subject"])
        if "body" in fields:
            good = good and _normal(state["body"]) == _normal(fields["body"])
        if "cc" in fields:
            good = good and _normal(fields["cc"]) in _normal(state["visible_text"])
        if not good:
            env.note(facts)
            return None
        return facts

    facts = env.wait_for(observed, timeout=90, interval=2, what="Thunderbird's unsaved compose fields")
    state = facts["compose"]
    return {**handle, "to": state["to"], "subject": state["subject"], "body": state["body"],
            "front": facts["front"]}


def _text_calls(value: str) -> list[str]:
    calls = []
    ascii_buffer = ""

    def flush() -> None:
        nonlocal ascii_buffer
        if ascii_buffer:
            calls.append(f"pyautogui.write({ascii_buffer!r}, interval=0.01)")
            ascii_buffer = ""

    for character in value:
        if character == "\n":
            flush()
            calls.append("pyautogui.press('enter')")
        elif character == "\t":
            flush()
            calls.append("pyautogui.press('tab')")
        elif character.isascii():
            ascii_buffer += character
        else:
            flush()
            calls.extend([
                "pyautogui.hotkey('ctrl','shift','u')",
                f"pyautogui.write('{ord(character):x}')",
                "pyautogui.press('enter')",
            ])
    flush()
    return calls


def type_in_compose(server: str, handle: dict, steps: list[dict]) -> dict:
    """Apply the requested body keystrokes, preserving the compose window's undo history."""
    if not isinstance(steps, list):
        raise TypeError("compose steps must be a list")
    env.activate(server, handle["compose_wid"])
    root = env.a11y(server)
    frame, count = _compose_frame(root)
    if count != 1:
        raise env.EnvError(f"expected one visible compose frame, saw {count}")
    documents = [node for node in frame.iter()
                 if accessibility_tree.visible(node)
                 and accessibility_tree.local_name(node.tag) == "document-web"
                 and ("body" in (node.attrib.get("name") or "").casefold()
                      or "editor" in (accessibility_tree.attribute(node, "class", "attribute", "") or "").casefold())]
    body = env.find_unique(
        frame,
        tags=("document-web",) if documents else ("text",),
        predicate=lambda node: (
            "body" in (node.attrib.get("name") or "").casefold()
            or "editor" in (accessibility_tree.attribute(node, "class", "attribute", "") or "").casefold()
        ),
        what="Thunderbird compose body",
    )
    point = accessibility_tree.center(body)
    if point is None:
        raise env.EnvError("Thunderbird's compose body has no unique positive accessibility bounds")
    calls = [f"pyautogui.click({point[0]}, {point[1]})"]
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or set(step) not in ({"keys"}, {"text"}):
            raise ValueError(f"compose step {index} must contain exactly keys or text")
        if "keys" in step:
            keys = step["keys"]
            if not isinstance(keys, list) or not keys or not all(isinstance(key, str) and key for key in keys):
                raise TypeError(f"compose step {index} keys must be a non-empty list of strings")
            if len(keys) == 1:
                calls.append(f"pyautogui.press({keys[0]!r})")
            else:
                calls.append("pyautogui.hotkey(" + ",".join(repr(key) for key in keys) + ")")
        else:
            if not isinstance(step["text"], str):
                raise TypeError(f"compose step {index} text must be str")
            calls.extend(_text_calls(step["text"]))
        calls.append("pyautogui.sleep(0.1)")
    desktop.run_gui(server, "; ".join(calls), timeout=120)

    def observed() -> dict[str, Any] | None:
        facts = mail_facts(server, handle)
        state = facts["compose"]
        if facts["instance_count"] == 1 and state["count"] == 1 and isinstance(state["body"], str):
            return facts
        env.note(facts)
        return None

    facts = env.wait_for(observed, timeout=45, interval=1, what="Thunderbird's edited compose body")
    state = facts["compose"]
    return {**handle, "to": state["to"], "subject": state["subject"], "body": state["body"],
            "front": facts["front"]}


def ready(server: str, handle: dict, expected: dict) -> dict:
    """Read and compare only the facts named by a task, plus the one-instance invariant."""
    allowed = {"folder", "unread", "message_subject", "compose", "front"}
    unknown = sorted(set(expected) - allowed)
    if unknown:
        raise ValueError(f"unknown Thunderbird readiness fact(s): {', '.join(unknown)}")
    facts = mail_facts(server, handle)
    problems = []
    if facts["instance_count"] != 1:
        problems.append(f"instance_count: expected 1, saw {facts['instance_count']!r}")
    for key in ("folder", "unread", "message_subject", "front"):
        if key in expected and facts.get(key) != expected[key]:
            problems.append(f"{key}: expected {expected[key]!r}, saw {facts.get(key)!r}")
    if "compose" in expected:
        wanted = expected["compose"]
        if not isinstance(wanted, dict):
            raise TypeError("expected compose facts must be a dict")
        compose_allowed = {"to", "subject", "body_contains", "body_lacks"}
        compose_unknown = sorted(set(wanted) - compose_allowed)
        if compose_unknown:
            raise ValueError(f"unknown compose readiness fact(s): {', '.join(compose_unknown)}")
        state = facts["compose"]
        if state.get("count") != 1:
            problems.append(f"compose: expected one window, saw {state.get('count')!r}")
        for key in ("to", "subject"):
            if key in wanted and state.get(key) != wanted[key]:
                problems.append(f"compose.{key}: expected {wanted[key]!r}, saw {state.get(key)!r}")
        for value in wanted.get("body_contains", []):
            if value not in state.get("body", ""):
                problems.append(f"compose.body: missing {value!r}")
        for value in wanted.get("body_lacks", []):
            if value in state.get("body", ""):
                problems.append(f"compose.body: unexpectedly contains {value!r}")
    return {"ok": not problems, "facts": facts, "problems": problems}
