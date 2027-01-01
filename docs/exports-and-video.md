# Printouts, diagrams, video and packages

Every download is made from one approved revision, with the branding in use when it was approved. Drafts can't be downloaded.

| Download | Best for |
|---|---|
| Printable checklist (PDF) | A clipboard or binder. Has tick boxes, exceptions and a line for name and date |
| Handbook (PDF) | One binder with every current procedure and a contents page |
| Flow diagram (SVG) | A wall poster or a document. Stays sharp at any size and opens in a browser |
| Offline package (ZIP) | A tablet without signal, or handing the procedure to someone without an account |
| Plain text | Pasting into a message |
| Mermaid source | Editing the diagram in a tool that supports Mermaid. Editors and admins only |
| Video (MP4) | A break-room screen, or people who prefer to watch |

## Handbook

**Print the handbook** on the Procedures page puts every current approved procedure in one PDF, in alphabetical order, each on a new page. The contents page is clickable on screen. Admins can print one job's handbook from **Jobs**, and it includes the procedures meant for everyone. Staff can print their own from **My training**.

The handbook uses today's branding throughout, unlike the other downloads. Each procedure shows its revision number, so an old binder can be checked against the site.

## Offline package

Unzip it and open `index.html`. It contains the checklist, the diagram, step photos, your logo and the video if one was made. `manifest.json` lists each file with a checksum, so you can prove a copy hasn't been changed.

## Video

Open an approved procedure and press **Make a video**. You get a title slide, one slide per step and per exception, and a closing slide. Step photos are shown beside the text. A step with several photos gets a slide for each. There is no narration. Each slide stays up long enough to read.

Videos are made by the background worker. Reload the page after a minute or two. If it stays on "Queued", the worker isn't running; see [Installing and hosting](deployment.md#background-worker).

## If your branding changes

Approved revisions keep their old look so that records stay accurate. The register shows a note on affected procedures. To refresh one, press **Correct**, save without changes, and approve the new revision. Staff will be asked to sign off again.

## Characters that don't print

Printouts and videos support Latin, Greek, Cyrillic and many other alphabets. Chinese, Japanese and Korean text, and most emoji, appear as empty boxes there. They do display normally on screen.
