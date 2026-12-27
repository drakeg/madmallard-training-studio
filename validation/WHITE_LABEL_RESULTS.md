# White-label acceptance results

Run on 26 December 2026 against [WHITE_LABEL.md](../WHITE_LABEL.md) with a fictional park: **Juniper Bend RV Resort**, portal **Juniper Academy**, color `#5b2a4e`, its own logo and favicon. `test_white_label` in `test_app.py` repeats the checks marked "test" on every CI run.

| Check | Result | How |
|---|---|---|
| Name, color and logo on sign-in, dashboard, staff, editor and admin pages | Pass | Test, and viewed in Chromium at 1280 and 390 px |
| Name and color in checklist, diagram, offline package; color in video | Pass | Test |
| Logo and color in the PDF | Pass | Looked at a rendered page |
| Emails come from the park's name and contain only its text | Pass | Received by a local mail server |
| No vendor name in any export or email | Pass | Test for exports; emails read by eye |
| No vendor name on pages | **Open** | The footer says "Powered by Mad Mallard Solutions" |
| Missing or damaged logo doesn't block exports | Pass | Test |
| Colors too light for white text are refused | Pass | Test |
| Approved exports never change after rebranding | Pass | Test |
| License notice for the bundled font in each package | Pass | Test |

## Found and fixed
- In-app help and AI settings said "Training Studio" to a customer's staff. They now use the portal name.
- The sign-in page's browser tab read "Owner access", and the drafting page's tab had no brand.

## Not built
- **Footer credit.** DESIGN.md asks for it and WHITE_LABEL.md asks for no unsolicited vendor marks. Whether customers can hide it, or pay to, is a business decision.
- Live preview and one-click reset in Branding, watermark, custom fonts and video intro. The last three are in the P2 backlog.
