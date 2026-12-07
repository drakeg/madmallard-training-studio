# Third-party integration plan
Planned, not bundled: whisper.cpp (MIT), Mermaid (MIT), HyperFrames (Apache-2.0). Verify exact upstream revision, dependency/model licenses and notices before integrating or redistributing. Application code is MIT; third-party code retains its license.

Optional worker builds whisper.cpp v1.8.3 (MIT), pinned commit 2eeeba56e9edd762b4b38467bab96c2517163158, and retains its LICENSE in the image. FFmpeg is installed from distribution packages; distribution copyright notices remain in the image. Model files are supplied separately by the operator. Review all transitive licenses before redistribution.
