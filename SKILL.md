---
name: video-ingestion
description: Download a single authorized Bilibili or YouTube video on Windows, confirm course metadata, organize it as a verified MP4, and maintain duplicate and provenance records. Use when a user provides a video URL for local course-library ingestion; do not use to bypass access controls or download media the user is not authorized to save.
---

# Video Ingestion

Turn one user-provided video URL into a verified, consistently named course-library MP4 by running the bundled pipeline.

## Required workflow

1. Locate this skill's `video_ingestion.py` and confirm `python`, `yt-dlp`, `ffmpeg`, and `ffprobe` are available.
2. Read metadata without downloading:

   ```powershell
   yt-dlp --dump-single-json --skip-download --no-playlist --no-warnings -- "<URL>"
   ```

3. Report the source title, uploader, duration, detected sequence, detected difficulty, and highest available resolution.
4. Ask the user to confirm the save root, course level (`基础` or `进阶`), course name, and subject. Never infer or silently fill these course fields from the title. Sequence and difficulty may be proposed from source metadata but must be shown before execution.
5. After confirmation, run:

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File "<skill-directory>\Invoke-VideoIngestion.ps1" -Url "<URL>" -Destination "<root>" -Level "<level>" -CourseName "<name>" -Subject "<subject>" -Yes -NonInteractive
   ```

6. If the pipeline reports a duplicate or filename collision, stop and ask the user to choose. Do not select overwrite or redownload implicitly.
7. Report completion only after the pipeline succeeds. Include the final absolute path and the verified media action. If it fails, report the failing stage and preserve the pipeline's authorization boundary.

## Constraints

- Handle one video or one explicit multipart episode per run; keep `--no-playlist` behavior.
- Default to the best available quality at or below 1080p and a final MP4.
- Use browser cookies only when the user owns the session and authorizes their use. Never expose or commit cookies.
- Do not bypass DRM, paywalls, membership, geographic restrictions, or other access controls.
- Keep downloads, indexes, archives, and event logs outside the skill repository under the confirmed save root.
- On Windows, prefer the PowerShell wrapper because it forwards Unicode arguments reliably.
