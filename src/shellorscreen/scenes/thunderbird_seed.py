"""Seed a Thunderbird profile for task packages: Jordan's account, an inbox, and drafts as Thunderbird saves them.

Shared by every task whose start state is Thunderbird. A package's setup writes the prefs into the profile's
prefs.js (where Thunderbird itself keeps them, so the profile holds no file of ours) and the inbox into the
account's mail folder, before it starts Thunderbird, then opens the windows its task needs. What a package
adds (a message its task is about, a compose window) stays in the package.

    inbox_messages()     the thirty messages of Jordan's inbox, deterministic
    pref_lines()         the prefs: the accounts, no first-run dialogs, plain-text compose
    merged_prefs(text)   a prefs.js with those prefs after what it already holds
    write_profile(dir)   prefs.js and the mbox files under dir/Mail/
    draft_message(...)   one draft in the form Thunderbird writes into a Drafts mbox

The account is written from Thunderbird's documented pref names and has NOT yet been run against the VM's
Thunderbird. To confirm there, on the first setup: no first-run dialog, the account and the inbox show, a
saved draft lands in Local Folders/Drafts (save_draft.py finds any profile's Drafts file, so another place
works too), and the mail stores are mbox files (storeContractID below).
"""
from __future__ import annotations

import email.utils
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

PERSONA_NAME = "Jordan Lee"
PERSONA_EMAIL = "jlee@acme.dev"
MAIL_HOST = "mail.acme.dev"            # the account's server; its mail is stored locally and never fetched
MBOX_STORE = "@mozilla.org/msgstore/berkeleystore;1"
LOCAL_FOLDERS = "mailbox://nobody@Local%20Folders"
BASE_TIME = datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc)

PEOPLE = {
    "priya": ("Priya Nair", "priya.nair@acme.dev"),
    "marcus": ("Marcus Chen", "marcus.chen@acme.dev"),
    "dana": ("Dana Whitfield", "dana.whitfield@acme.dev"),
    "wei": ("Wei Zhang", "wei.zhang@acme.dev"),
    "elena": ("Elena Rossi", "elena.rossi@acme.dev"),
    "tomas": ("Tomas Berg", "tomas.berg@acme.dev"),
    "gitea": ("Acme Git", "notifications@git.acme.dev"),
    "hostwell": ("Hostwell Billing", "billing@hostwell.example"),
    "people": ("People Ops", "people@acme.dev"),
    "it": ("IT Helpdesk", "helpdesk@acme.dev"),
}

# (sender, subject, body lines, read?) in date order; each is dated a little after the last.
INBOX = [
    ("people", "Welcome back: Q3 planning calendar", ["The Q3 planning sessions are on the shared calendar.", "Please add your topics by Friday."], True),
    ("marcus", "Staging database upgrade window", ["I would like to move staging to PostgreSQL 16 next week.", "Any objection to Tuesday evening?"], True),
    ("gitea", "[acme/webapp] Pull request #212: Add rate limiting", ["Marcus Chen opened a pull request.", "https://git.acme.dev/acme/webapp/pulls/212"], True),
    ("priya", "Release 2026.10.1 scope", ["Draft scope is in the tracker.", "Shout if something you own is missing."], True),
    ("hostwell", "Your August invoice is ready", ["Your invoice for August is available in the billing portal.", "https://billing.hostwell.example/invoices"], True),
    ("dana", "Infra budget: Q3 actuals", ["Could each team confirm its hosting spend for the quarter?", "I am collecting numbers for the review."], True),
    ("wei", "Flaky checkout test", ["The smoke test fails about one run in ten.", "I will capture logs on the next failure."], True),
    ("it", "Scheduled maintenance: VPN", ["The VPN gateway will restart on Saturday at 02:00.", "Connections drop for about five minutes."], True),
    ("gitea", "[acme/webapp] Issue #431: Export drops non-ASCII names", ["Wei Zhang opened an issue.", "https://git.acme.dev/acme/webapp/issues/431"], True),
    ("elena", "Settings page dark mode", ["New contrast values are in the design file.", "The toggle label needs another look."], True),
    ("tomas", "Lunch on Thursday?", ["A few of us are trying the new place on Harbor Street.", "Let me know if you want a seat."], True),
    ("priya", "Re: Release 2026.10.1 scope", ["Added the audit-trail work.", "Marcus, can you size it?"], True),
    ("marcus", "Re: Staging database upgrade window", ["Tuesday at 18:00 works for me.", "I will post the runbook beforehand."], True),
    ("dana", "Re: Infra budget: Q3 actuals", ["Thanks. Please send invoices or totals by the 30th.", "Finance books hosting under the infra line."], True),
    ("gitea", "[acme/webapp] Pull request #215: Fix login redirect on Safari", ["Elena Rossi opened a pull request.", "https://git.acme.dev/acme/webapp/pulls/215"], True),
    ("people", "Benefits enrollment opens Monday", ["Open enrollment runs for two weeks.", "Details are on the intranet."], True),
    ("wei", "Re: Flaky checkout test", ["Found it: a race in the cart reset.", "Fix is in the branch, please review."], True),
    ("hostwell", "Payment received: thank you", ["We received your payment for invoice HW-2026-0801.", "No action is needed."], True),
    ("elena", "Onboarding screenshots", ["The docs still show the old sidebar.", "I can re-export them if someone reviews the copy."], True),
    ("it", "Laptop refresh survey", ["Please pick your preferred model by the end of the month.", "The survey takes two minutes."], True),
    ("marcus", "Runbook: database failover", ["First draft is in the wiki.", "Comments welcome, especially on the rollback steps."], True),
    ("priya", "Code freeze dates", ["Freeze starts October 5 and lifts October 12.", "The release branch is cut on the 5th."], True),
    ("gitea", "[acme/webapp] Pull request #219: Upgrade React", ["Jordan Lee was requested as a reviewer.", "https://git.acme.dev/acme/webapp/pulls/219"], True),
    ("tomas", "Notes from the infra sync", ["Action items: certificates, alerting, image size.", "I put owners next to each item."], True),
    ("dana", "Reminder: hosting totals", ["A gentle reminder about the quarter's hosting totals.", "Friday is the cutoff for the review pack."], True),
    ("hostwell", "Your September invoice is ready", ["Your invoice for September is available in the billing portal.", "https://billing.hostwell.example/invoices/HW-2026-0901"], False),
    ("wei", "Regression pass plan", ["I plan to start the regression pass on Monday.", "Staging needs to be stable by then."], False),
    ("priya", "2026.10.1 release: open items", ["Five items are still open.", "Please update your status in the tracker today."], False),
    ("elena", "Re: Settings page dark mode", ["Updated the toggle label.", "Ready for review whenever you are."], False),
    ("gitea", "[acme/webapp] Pull request #221: Add audit trail", ["Marcus Chen requested your review.", "https://git.acme.dev/acme/webapp/pulls/221"], False),
]


def _address(key: str) -> str:
    name, address = PEOPLE[key]
    return f"{name} <{address}>"


def mbox_message(*, sender: str, to: str, subject: str, body: str, date: datetime, message_id: str,
                 unread: bool = False) -> bytes:
    """One received message in a mail folder's mbox file, as Thunderbird stores it."""
    msg = EmailMessage()
    msg["Return-Path"] = f"<{email.utils.parseaddr(sender)[1]}>"
    msg["Message-ID"] = f"<{message_id}>"
    msg["Date"] = email.utils.format_datetime(date)
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["MIME-Version"] = "1.0"
    msg.set_content(body, subtype="plain", charset="utf-8", cte="7bit")
    head = (f"From - {date.strftime('%a %b %d %H:%M:%S %Y')}\n"
            f"X-Mozilla-Status: {'0000' if unread else '0001'}\nX-Mozilla-Status2: 00000000\n"
            f"X-Mozilla-Keys:{' ' * 80}\n")
    return head.encode("ascii") + msg.as_bytes() + b"\n"


def inbox_messages(extra: list[tuple[str, str, list[str], bool]] | None = None) -> list[bytes]:
    """Jordan's inbox as mbox messages, oldest first. `extra` adds a task's own messages after the thirty."""
    out = []
    for index, (who, subject, lines, read) in enumerate(INBOX + list(extra or [])):
        date = BASE_TIME + timedelta(hours=27 * index + (index * 7) % 5, minutes=(index * 13) % 50)
        out.append(mbox_message(
            sender=_address(who), to=f"{PERSONA_NAME} <{PERSONA_EMAIL}>", subject=subject,
            body="\n".join(lines) + "\n", date=date, message_id=f"inbox-{index + 1:03d}@acme.dev", unread=not read))
    return out


def draft_message(*, body: str, to: str, subject: str, attachments: list[tuple[str, bytes]] = (),
                  sender: str = f"{PERSONA_NAME} <{PERSONA_EMAIL}>", date: datetime | None = None,
                  message_id: str = "draft-1@acme.dev", html: bool = False, deleted: bool = False) -> bytes:
    """One draft in the form Thunderbird writes into a Drafts mbox: separator, X-Mozilla headers, MIME.

    `html` writes the body as multipart/alternative (plain and HTML), as an HTML composition does;
    `deleted` sets the flag Thunderbird puts on the older version of a draft it has replaced.
    """
    date = date or datetime(2026, 9, 30, 16, 40, 10, tzinfo=timezone.utc)
    msg = EmailMessage()
    msg["Message-ID"] = f"<{message_id}>"
    msg["Date"] = email.utils.format_datetime(date)
    msg["X-Mozilla-Draft-Info"] = "internal/draft; vcard=0; receipt=0; DSN=0; uuencode=0; attachmentreminder=0; deliveryformat=0"
    msg["User-Agent"] = "Mozilla Thunderbird"
    msg["MIME-Version"] = "1.0"
    msg["To"] = to
    msg["From"] = sender
    msg["Subject"] = subject
    msg.set_content(body, subtype="plain", charset="utf-8", cte="7bit")
    if html:
        paragraphs = "".join(f"<p>{line or '<br>'}</p>" for line in body.split("\n"))
        msg.add_alternative(f"<html><body>{paragraphs}</body></html>", subtype="html", charset="utf-8")
    for name, data in attachments:
        msg.add_attachment(data, maintype="application", subtype="pdf", filename=name)
    for index, part in enumerate(p for p in msg.walk() if p.is_multipart()):
        part.set_boundary(f"------------{index:024x}")        # the same bytes every run
    head = (f"From - {date.strftime('%a %b %d %H:%M:%S %Y')}\n"
            f"X-Mozilla-Status: {'0008' if deleted else '0000'}\nX-Mozilla-Status2: 00000000\n"
            f"X-Mozilla-Keys:{' ' * 80}\nFCC: {LOCAL_FOLDERS}/Sent\nBCC: \nX-Identity-Key: id1\n")
    return head.encode("ascii") + msg.as_bytes() + b"\n"


def pref_lines() -> str:
    """The prefs: Local Folders, Jordan's account (mail kept locally), quiet start, plain-text compose."""
    prefs: dict[str, Any] = {
        # accounts: server1 is Local Folders, server2 is Jordan's account (id1), whose mail is never fetched
        "mail.accountmanager.accounts": "account1,account2",
        "mail.accountmanager.defaultaccount": "account2",
        "mail.accountmanager.localfoldersserver": "server1",
        "mail.account.account1.server": "server1",
        "mail.account.account2.server": "server2",
        "mail.account.account2.identities": "id1",
        "mail.server.server1.type": "none",
        "mail.server.server1.hostname": "Local Folders",
        "mail.server.server1.userName": "nobody",
        "mail.server.server1.name": "Local Folders",
        "mail.server.server1.directory-rel": "[ProfD]Mail/Local Folders",
        "mail.server.server1.storeContractID": MBOX_STORE,
        "mail.server.server2.type": "pop3",
        "mail.server.server2.hostname": MAIL_HOST,
        "mail.server.server2.userName": "jlee",
        "mail.server.server2.name": PERSONA_EMAIL,
        "mail.server.server2.directory-rel": f"[ProfD]Mail/{MAIL_HOST}",
        "mail.server.server2.storeContractID": MBOX_STORE,
        "mail.server.server2.check_new_mail": False,
        "mail.server.server2.login_at_startup": False,
        "mail.identity.id1.fullName": PERSONA_NAME,
        "mail.identity.id1.useremail": PERSONA_EMAIL,
        "mail.identity.id1.valid": True,
        "mail.identity.id1.smtpServer": "smtp1",
        "mail.identity.id1.compose_html": False,
        "mail.identity.id1.draft_folder": f"{LOCAL_FOLDERS}/Drafts",
        "mail.identity.id1.draft_folder_picker_mode": "1",
        "mail.identity.id1.fcc_folder": f"{LOCAL_FOLDERS}/Sent",
        "mail.identity.id1.fcc_folder_picker_mode": "1",
        "mail.identity.id1.stationery_folder": f"{LOCAL_FOLDERS}/Templates",
        "mail.identity.id1.tmpl_folder_picker_mode": "1",
        "mail.smtpservers": "smtp1",
        "mail.smtpserver.smtp1.hostname": "smtp.acme.dev",
        "mail.smtpserver.smtp1.username": "jlee",
        "mail.smtpserver.smtp1.port": 587,
        # a quiet start: no default-client prompt, start page, update or telemetry notices
        "mail.shell.checkDefaultClient": False,
        "mail.provider.suppress_dialog_on_startup": True,
        "mailnews.start_page.enabled": False,
        "mail.spotlight.firstRunDone": True,
        "mail.rights.version": 1,
        "app.update.auto": False,
        "app.update.enabled": False,
        "datareporting.policy.dataSubmissionEnabled": False,
        "datareporting.healthreport.uploadEnabled": False,
        "toolkit.telemetry.enabled": False,
        "toolkit.telemetry.reportingpolicy.firstRun": False,
        "mail.chat.enabled": False,
        "mail.uidensity": 1,
    }

    def literal(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int):
            return str(value)
        return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'

    return "".join(f'user_pref("{key}", {literal(value)});\n' for key, value in prefs.items())


def merged_prefs(existing: str = "") -> str:
    """A prefs.js holding `existing` and then these prefs; Thunderbird reads it in order, so the later value wins."""
    head = existing if not existing or existing.endswith("\n") else existing + "\n"
    return head + pref_lines()


def write_profile(profile: Path, extra_messages: list[tuple[str, str, list[str], bool]] | None = None) -> dict[str, Any]:
    """Write the prefs into prefs.js and the account's mail folders under a (not running) profile directory."""
    (profile / "Mail" / "Local Folders").mkdir(parents=True, exist_ok=True)
    inbox_dir = profile / "Mail" / MAIL_HOST
    inbox_dir.mkdir(parents=True, exist_ok=True)
    prefs = profile / "prefs.js"
    prefs.write_text(merged_prefs(prefs.read_text(encoding="utf-8") if prefs.exists() else ""), encoding="utf-8")
    messages = inbox_messages(extra_messages)
    (inbox_dir / "Inbox").write_bytes(b"".join(messages))
    return {"profile": str(profile), "inbox_messages": len(messages)}
