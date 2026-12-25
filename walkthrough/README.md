# Walkthrough video

`walkthrough.mp4` shows the concept in three minutes, with narration and subtitles. `walkthrough.srt` holds the same subtitles as a file.

| In the video | |
|---|---|
| Real | The contract, the encryption, the key service, the loader and the review tool, on a local test chain |
| Simulated | The two agents, the AI reviewers and the wallet. The voice is synthetic |

Agent B's model is a small function: it counts 31 crates only if the approved text reached it, and 40 otherwise. The recording stops with an error if the system does not refuse or allow Agent B as the story says.

This does not show ERA itself. `demo_era.py` runs against a real ERA server.

## Record it again

First do the set-up in the [main README](../README.md#try-it). You also need Node.js with Playwright, and ffmpeg.

1. Change the words in `narration.json`, if you want to.
2. Download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from the [Kokoro model release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0) into a folder. Then make the voice, in a separate Python environment with `kokoro-onnx` and `soundfile`:

   ```bash
   python walkthrough/voice.py MODEL_FOLDER VOICE_FOLDER
   ```

3. Start the stage. It prints an address:

   ```bash
   .venv/bin/python -m walkthrough.stage
   ```

4. In another terminal, record. This takes about four minutes. Start the stage again before each recording:

   ```bash
   node walkthrough/record.js 'ADDRESS' VOICE_FOLDER walkthrough.mp4
   ```

`record.js` holds the story. Each line of narration starts together with its actions, so new words stay in step with the picture.
