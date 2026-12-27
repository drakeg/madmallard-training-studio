# Third-party integration plan
Mermaid (MIT) is an export format only and is not bundled. HyperFrames is not used. Verify exact upstream revision, dependency/model licenses and notices before integrating or redistributing. Application code is MIT; third-party code retains its license.

Optional worker builds whisper.cpp v1.8.3 (MIT), pinned commit 2eeeba56e9edd762b4b38467bab96c2517163158, and retains its LICENSE in the image. FFmpeg is installed from distribution packages; distribution copyright notices remain in the image. Model files are supplied separately by the operator. Review all transitive licenses before redistribution.

Email uses only the Python standard library. Python packages: Flask, waitress, psycopg, ReportLab (BSD), Pillow (MIT-CMU) and Markdown (BSD). DejaVu Sans is bundled in `fonts/` with its license, embedded in PDFs and drawn into videos; the license is included in every offline package. FFmpeg is called as a separate program.
