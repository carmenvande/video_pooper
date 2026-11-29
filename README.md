# 🎬 video_pooper

Make fun AI videos with a simple Python script. You tell it what happens, it makes the videos!

## 🤔 What it does

You give it a list of **scenes**. Each scene is a tiny text file saying what you want to happen. The script asks [OpenRouter](https://openrouter.ai) to make a short video for each scene, waits for it, saves the videos, and can stitch them into one video.

Think of it like ordering custom cartoons 🎨:
1. Write what you want in plain words.
2. Add a starting picture (optional!).
3. Press go.
4. Get back video files!

## 📁 These files are just examples!

Everything in `config.json`, `scenes/`, and `assets/` is just an **example to help you start**. Nothing is special — swap it all for your own stuff!

- `config.json` — example settings. Change it or replace it.
- `scenes/00_intro.txt` + `scenes/01_raccoon.txt` — example scene prompts (a playful raccoon adventure 🦝!). One scene = one text file. Write your own scenes in plain words!
- `assets/cover.jpg` + `assets/forest.jpg` — example **reference photos**. Use your own pictures or leave them out.
- `videos/` — where your finished videos pop out. 🎉

## 📸 Reference photos start your scene!

This is a super cool trick: if you give a scene a **reference photo**, that photo becomes the **first frame** of your video. The video **starts from your picture** and brings it to life! 🖼️✨

- On a scene, add `"first_frame": "assets/my_photo.jpg"` to use that photo just for that scene.
- In `config.json`, set `"default_first_frame": "assets/cover.jpg"` to use one starting photo for **every** scene.
- A scene can also turn it off: `"first_frame": null` or `"first_frame": ""`. No starting photo, no problem!
- PNG, JPG, JPEG, WEBP, GIF, and more work. Just keep the picture inside your project folder.

In the example, `assets/cover.jpg` starts scene 1, and `assets/forest.jpg` starts the raccoon scene. 🐾

## 🚀 How to run it (3 easy steps)

1. **Install Python 3.10+** and the one helper library:
   ```sh
   pip install requests
   ```
2. **Add your key.** Make a key at OpenRouter and keep it secret! 🤫
   ```sh
   export OPENROUTER_API_KEY="your_key_here"
   ```
3. **Press go!**
   ```sh
   python3 video_gen_v1.py
   ```

That's it! Watch it work. Run it from any folder — it finds `config.json` and your scenes next to the script.

## 🎨 Make your own scenes

Edit `config.json`:

```json
{
  "model": "heygen/heygen-video-1",
  "output_dir": "videos",
  "default_duration": 5,
  "default_first_frame": "assets/cover.jpg",
  "scenes": [
    { "file": "scenes/my_scene.txt" },
    { "file": "scenes/another.txt", "duration": 8, "first_frame": "assets/me.jpg" }
  ]
}
```

- `scenes/....txt` — just type your scene! e.g. `A raccoon rides a skateboard through a neon forest.`
- `duration` — seconds, a whole number like `5` or `8`.
- `model` — pick any video model your OpenRouter account supports.
- `output_dir` — where videos are saved. Made for you automatically.

## 📦 What you get back

- Your videos in `videos/`, named like `my_scene_20261129_130856_017937.mp4`. Nothing gets overwritten! 💾
- A `videos/videos.txt` list. Want **one** final video? Install **FFmpeg** and run:

```sh
cd videos
ffmpeg -f concat -safe 0 -i videos.txt -c copy final_video.mp4
```

If one scene has a hiccup, the others still finish, and everything already made stays safe. The script prints what worked and what didn't. 🙂

## ✨ Fun extras

- `"max_concurrency": 3` makes several scenes at once (default `1`, one at a time).
- Your secret key is kept safe — it's sent to OpenRouter, and never to random video websites. 🔒
- Works great for silly stories, birthday cards, comics, and dream scenes. Have fun! 🎉

---

The full detailed guide is saved in **`README_original.md`**. This short version is everything you need to start. 🚀
