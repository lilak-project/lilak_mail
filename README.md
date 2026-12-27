# lilak mail

One person's mail, read and written from a LILAK portal: a rack-look service
(`lilak_rack/mail/`, beside `racklist/`) that keeps a copy of a Gmail mailbox,
shows it by conversation, and sends from each address through that address's
own server.

- **Receiving** — Gmail over IMAP, read-only fetch (`backend/sync.py`); read,
  archive and trash go to Gmail first and then to the local copy.
- **Sending** — `backend/send.py`: a 10 s wait in which it can be cancelled,
  never retried on its own.
- **Who may enter** — the portal account `admin` and one manager account, both with the settings.
- **Kept on the host only** — the mail DB, the outbox, the passwords
  (macOS keychain, or a 600 file named by `password_file`), who may enter.
- **Carried by portal sync** — drafts and favourites, one small file each in
  the project folder.

Settings: copy `accounts.example.json` to `~/mail_app/accounts.json` and fill it
in. `MAIL_DATA_DIR`, `MAIL_ACCOUNTS`, `MAIL_OWNER`, `MAIL_UNLOCK_MARK` (a file
that exists only while an encrypted mail folder is open) override the defaults.

**Names from authors.** With `authors` in the mailbox's share set, a known address is shown as
`nickname (affiliation)`, the address lines are searched by name, nickname and affiliation, and an unknown address
can be registered as an author (the `+` by it). The page reads and writes authors itself, as the signed-in person;
the mail service sends it nothing. A header never carries the nickname.

**More than one mailbox.** Each further project of the service is a mailbox of
its own, kept whole under `<accounts folder>/projects/<random id>/`; the first
project (`MAIL_FIRST`, `mail`) stays where it was. To make one: a portal manager
creates the project, gives the person admin of that project (and sets the mail
service to *Private*, so they see its card), then `admin` opens the project and
names the owner. The host approves the new folder once: a request appears in
the portal when the folder is inside the portal's home; outside it (a mail
folder mounted at `/mail/open`) none does, and a manager adds
`<accounts folder>/projects` under Outside paths by hand, once for all boxes. Deleting the project
leaves the box on disk; a new project of the same name starts empty.

Checks, on fake servers only (no real mail is touched):

    for t in tests/test_*.py; do ../../service_manager/.venv/bin/python $t; done
    ../../service_manager/.venv/bin/python tests/demo.py 8391    # a screen to click through
