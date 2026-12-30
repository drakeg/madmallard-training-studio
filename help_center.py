"""In-app help. docs/*.md is the single source, shown both here and on GitHub."""
import re
from functools import lru_cache
from html import escape
from pathlib import Path

import markdown

DOCS = Path(__file__).parent / 'docs'
# slug (file name), title, minimum role level (0 staff, 1 editor, 2 admin), summary
TOPICS = [
    ('getting-started', 'Getting started', 0, 'What Training Studio does, who does what, and the words it uses.'),
    ('staff-guide', 'Reading and signing off procedures', 0, 'For everyone being trained.'),
    ('writing-procedures', 'Writing, approving and tracking', 1, 'Drafts, corrections, exceptions, approval and training records.'),
    ('recordings-and-ai', 'Recordings, transcripts and AI', 1, 'Turn a spoken walkthrough into steps.'),
    ('exports-and-video', 'Printouts, diagrams, video and packages', 1, 'What each download is for.'),
    ('admin-guide', 'Administrator guide', 2, 'People, roles, jobs, branding, AI, records and routine upkeep.'),
    ('backup-and-restore', 'Backup and restore', 2, 'Keep a copy, or move to another server.'),
    ('deployment', 'Installing and hosting', 2, 'Vercel with Neon, Docker, recording storage and the background worker.'),
    ('troubleshooting', 'Troubleshooting', 0, 'What a message means and how to fix it.'),
]
# Endpoint -> the topic its "Help with this page" link opens
HELP_FOR = {'index': 'getting-started', 'training': 'staff-guide', 'procedure': 'staff-guide', 'account': 'staff-guide', 'two_factor': 'staff-guide',
            'edit_revision': 'writing-procedures', 'recordings': 'recordings-and-ai', 'recording_transcript': 'recordings-and-ai',
            'source_draft': 'recordings-and-ai', 'training_records': 'writing-procedures', 'admin': 'admin-guide', 'people': 'admin-guide',
            'branding': 'admin-guide', 'ai_settings': 'recordings-and-ai', 'jobs': 'admin-guide', 'storage_page': 'deployment', 'backup_page': 'backup-and-restore',
            'mail_settings': 'deployment'}


def topic_html(slug, portal):
    """The guide under the customer's own portal name, so a white-label site doesn't show ours."""
    return rendered(slug).replace('Training Studio', escape(portal))


@lru_cache(maxsize=None)
def rendered(slug):
    html = markdown.markdown((DOCS / f'{slug}.md').read_text(encoding='utf-8'), extensions=['tables', 'fenced_code', 'toc', 'sane_lists', 'def_list'])
    return re.sub(r'href="([a-z-]+)\.md(#[^"]*)?"', lambda m: f'href="/help/{m[1]}{m[2] or ""}"', html)
