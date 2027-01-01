# Project rules

- IMAP operations must be strictly read-only: connect with `readonly=True` and retrieve message bodies only with `(BODY.PEEK[])`. Never modify server-side unread flags.
- Never add `smtplib` or outbound network calls.
- Treat all email content as untrusted. Never execute links or scripts found in messages.
- Develop incrementally: implement and verify one module at a time.
