# lilak mail

One person's mail, read and written from a LILAK portal: a rack-look service
(`lilak_rack/mail/`, beside `racklist/`) that keeps a copy of a Gmail mailbox,
shows it by conversation, and sends from each address through that address's
own server.

- **Receiving** — Gmail over IMAP, read-only fetch (`backend/sync.py`); read,
  archive and trash go to Gmail first and then to the local copy.
- **Sending** — `backend/send.py`: a 10 s wait in which it can be cancelled,
  never retried on its own.
- **Who may enter** — the portal account `admin` and one manager account.
- **Kept on the host only** — the mail DB, the outbox, the passwords
  (macOS keychain, or a 600 file named by `password_file`), who may enter.
- **Carried by portal sync** — drafts and favourites, one small file each in
  the project folder.

Settings: copy `accounts.example.json` to `~/mail_app/accounts.json` and fill it
in. `MAIL_DATA_DIR`, `MAIL_ACCOUNTS`, `MAIL_OWNER`, `MAIL_UNLOCK_MARK` (a file
that exists only while an encrypted mail folder is open) override the defaults.

Checks, on fake servers only (no real mail is touched):

    for t in tests/test_*.py; do ../../service_manager/.venv/bin/python $t; done
    ../../service_manager/.venv/bin/python tests/demo.py 8391    # a screen to click through
