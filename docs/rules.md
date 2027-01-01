# Rules

Uni Mail Watch classifies messages with a local `rules.json` file. Rules are evaluated locally (no LLM, no network classification service).

## File location

- **Installed app**: `%LOCALAPPDATA%\UniMailWatch\rules.json`
- **Development/source run**: `rules.json` in the repository root
- **Template**: `rules.example.json`

## Priority levels

Rules are evaluated in this fixed order:

1. `URGENT`
2. `ACADEMIC`
3. `CLUB`
4. `IGNORE`
5. `NORMAL` (default when nothing matches)

The first matching tier wins. Each tier can also set `suppress_toast`:

```json
"suppress_toast": true
```

When `suppress_toast` is `true`, matching mail is still recorded/digested, but no Windows toast is shown.

## Matching fields

Each tier may define these optional lists:

| Field | Matches against | Match behavior |
| --- | --- | --- |
| `sender_contains` | Sender address/display name | Case-insensitive substring |
| `subject_keywords` | Subject line | Whole-word keyword match |
| `body_keywords` | Fetched message text/snippet | Whole-word keyword match |
| `attachment_keywords` | Attachment filenames (names only) | Whole-word keyword match |

Notes:

- Keyword matching is case-insensitive and punctuation-aware (`exam_timetable.pdf` can match `timetable`).
- Attachment matching uses filenames only; attachment contents are not decoded or opened.
- A rule file can omit fields; omitted/empty fields simply do not match.

## Example

This example is adapted from `rules.example.json`:

```json
{
  "URGENT": {
    "sender_contains": ["@dept.university.edu", "exam-office@"],
    "subject_keywords": ["exam", "deadline", "viva", "rescheduled"],
    "body_keywords": ["deadline", "submission", "revised examination timetable"],
    "attachment_keywords": ["timetable", "hall_allocation"],
    "suppress_toast": false
  },
  "ACADEMIC": {
    "sender_contains": ["@university.edu", "moodle@"],
    "subject_keywords": ["lecture", "assignment", "tutorial", "lab sheet"],
    "body_keywords": ["lecture", "assignment", "tutorial"],
    "attachment_keywords": ["rubric", "syllabus", "assignment"],
    "suppress_toast": false
  },
  "CLUB": {
    "sender_contains": [],
    "subject_keywords": ["club", "society", "event"],
    "body_keywords": [],
    "attachment_keywords": [],
    "suppress_toast": false
  },
  "IGNORE": {
    "sender_contains": ["no-reply@", "newsletter@"],
    "subject_keywords": ["daily digest", "weekly roundup"],
    "body_keywords": [],
    "attachment_keywords": [],
    "suppress_toast": true
  }
}
```

## Tips

- Start with `rules.example.json`, then tailor sender domains and keywords to your mailbox.
- Keep `IGNORE` rules narrow to avoid hiding important mail.
- Use `attachment_keywords` for cases where the subject is vague but the filename is meaningful.
