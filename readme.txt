曹总视频制作脚本说明
====================

本目录下主要有 4 个 Python 脚本：

1. render_jianying_like.py
   作用：读取 workflow/ 里的剪映草稿结构，使用本地照片素材渲染一个接近剪映模板效果的视频。

   默认读取：
   - 草稿目录：workflow/
   - 图片素材目录：image/ 和 照片/
   - 默认输出目录：输出/

   当前效果：
   - 图片按文件名自然排序播放，例如 1.jpeg、2.jpg、10.jpg 会按 1、2、10 顺序播放。
   - 第一个居中主画面默认额外停留 1 秒。
   - 可以设置总时长。
   - 可以设置播放到某个时间后，自动切换到指定最后一张照片。
   - 切换到最后照片后，可以居中叠加一张透明背景的祝福语图片，并持续到视频结束。

   常用命令：

   查看可用草稿：
       python3 render_jianying_like.py --list-drafts

   渲染默认视频：
       python3 render_jianying_like.py --output 输出/退休_顺序播放.mp4

   渲染 60 秒视频：
       python3 render_jianying_like.py --duration 60 --output 输出/退休_60秒.mp4

   前 50 秒播放照片，之后切换到最后一张照片，视频总长 60 秒：
       python3 render_jianying_like.py --duration 60 --play-seconds 50 --final-photo IMG_2924.PNG --output 输出/退休_60秒_结尾照片.mp4

   前 50 秒播放照片，之后切换到最后一张照片，并居中叠加透明祝福语图片：
       python3 render_jianying_like.py --duration 60 --play-seconds 50 --final-photo IMG_2924.PNG --blessing-image 祝福语.png --output 输出/退休_60秒_结尾祝福语.mp4

   调整第一张照片额外停留时间，例如改为 2 秒：
       python3 render_jianying_like.py --first-photo-hold-extra 2 --output 输出/退休_第一张停留2秒.mp4

   只渲染前 5 秒，用于快速预览：
       python3 render_jianying_like.py --max-seconds 5 --scale 0.5 --preset ultrafast --output 输出/preview_5s.mp4

   常用参数：
   - --duration 秒数：设置最终视频总时长。
   - --play-seconds 秒数：正常播放到第几秒后切换最后照片。
   - --final-photo 图片路径：切换后固定显示的最后照片。
   - --blessing-image 图片路径：切换到最后照片后，居中叠加的透明祝福语图片。
   - --blessing-width-ratio 数值：祝福语图片最大宽度占视频宽度比例，默认 0.72。
   - --blessing-height-ratio 数值：祝福语图片最大高度占视频高度比例，默认 0.32。
   - --blessing-opacity 数值：祝福语图片透明度，0 到 1，默认 1。
   - --first-photo-hold-extra 秒数：第一张居中照片额外停留时间，默认 1 秒。
   - --scale 比例：缩放输出尺寸，预览时可用 0.5 或 0.25。
   - --fps 帧率：默认 30。
   - --no-audio：不使用音频。


2. render_photo_fly_in_out.py
   作用：把一个图片文件夹里的照片做成飞入、停留、飞出的照片拼贴视频。

   默认读取：
   - 图片目录：优先 photos/、images/，如果没有则使用 照片/
   - 默认输出目录：输出/

   常用命令：

   使用默认 照片/ 目录生成视频：
       python3 render_photo_fly_in_out.py --output 输出/照片飞进飞出.mp4

   指定图片目录：
       python3 render_photo_fly_in_out.py image --output 输出/image_照片飞进飞出.mp4

   只使用前 10 张图片：
       python3 render_photo_fly_in_out.py 照片 --limit 10 --output 输出/照片飞进飞出_10张.mp4

   按数字排序播放：
       python3 render_photo_fly_in_out.py 照片 --sort numeric --output 输出/照片飞进飞出_数字排序.mp4

   快速低清预览：
       python3 render_photo_fly_in_out.py 照片 --limit 5 --scale 0.4 --fps 15 --preset ultrafast --output 输出/照片飞进飞出_预览.mp4

   常用参数：
   - --limit 数量：限制使用多少张图片，0 表示全部。
   - --sort name/numeric/mtime：按文件名、数字、修改时间排序。
   - --shuffle：打乱顺序。
   - --card-duration 秒数：每张照片停留和运动的总时长。
   - --stagger 秒数：相邻照片出现的间隔。
   - --scale 比例：缩放输出尺寸。


3. concat_videos_fade_1080p.py
   作用：把多个视频按顺序拼接，并在片段之间加入淡入淡出转场。

   默认读取：
   - 视频目录：优先 videos/、clips/，如果没有则使用 拼接/
   - 默认输出目录：输出/

   常用命令：

   拼接默认 拼接/ 目录下的视频：
       python3 concat_videos_fade_1080p.py --output 输出/拼接_淡入淡出_1080p.mp4

   指定输入目录：
       python3 concat_videos_fade_1080p.py 拼接 --output 输出/拼接_指定目录.mp4

   指定具体视频顺序：
       python3 concat_videos_fade_1080p.py 拼接/1.mp4 拼接/2.mp4 拼接/3.mp4 --sort given --output 输出/拼接_指定顺序.mp4

   使用 1.5 秒转场：
       python3 concat_videos_fade_1080p.py 拼接 --transition 1.5 --output 输出/拼接_1点5秒转场.mp4

   不保留音频：
       python3 concat_videos_fade_1080p.py 拼接 --no-audio --output 输出/拼接_无音频.mp4

   常用参数：
   - --transition 秒数：转场时长，默认 1 秒。
   - --transition-type 类型：FFmpeg xfade 转场类型，默认 fade。
   - --sort auto/given/name/numeric/natural/mtime：输入排序方式。
   - --fit contain/cover/stretch：视频适配画布方式，默认 contain。
   - --width/--height：输出分辨率，默认 1920x1080。
   - --fps：输出帧率，默认 30。
   - --no-audio：关闭音频。


4. add_bgm_ducking.py
   作用：给指定视频添加指定背景音乐。视频长度以原 MP4 为准；背景音乐会循环并裁剪到视频长度。原视频声音保持不变，原视频中有声音的片段会自动压低背景音乐音量。

   常用命令：

   给视频添加背景音乐：
       python3 add_bgm_ducking.py 输入视频.mp4 背景音乐.mp3 --output 输出/加背景音乐.mp4

   调整背景音乐基础音量：
       python3 add_bgm_ducking.py 输入视频.mp4 背景音乐.mp3 --music-volume 0.45 --output 输出/加背景音乐_音量45.mp4

   原视频有声音时，让背景音乐压得更低：
       python3 add_bgm_ducking.py 输入视频.mp4 背景音乐.mp3 --duck-ratio 16 --output 输出/加背景音乐_更强压低.mp4

   原视频有声音时，让背景音乐恢复得更慢：
       python3 add_bgm_ducking.py 输入视频.mp4 背景音乐.mp3 --release 900 --output 输出/加背景音乐_慢恢复.mp4

   常用参数：
   - --music-volume 数值：背景音乐基础音量，默认 0.35。
   - --duck-threshold 数值：原视频声音达到多少时触发压低背景音乐，默认 0.03。
   - --duck-ratio 数值：压低强度，数值越大，原视频有声音时背景音乐越低，默认 12。
   - --attack 毫秒：开始压低背景音乐的反应速度，默认 20。
   - --release 毫秒：原视频变安静后背景音乐恢复速度，默认 650。
   - --audio-bitrate：输出音频码率，默认 192k。


依赖环境
========

需要安装：
- Python 3
- Pillow
- FFmpeg 和 FFprobe

可选：
- numpy：加速部分背景计算。
- opencv-python/cv2：如果模板里引用视频素材，读取视频帧时会用到。

检查 FFmpeg 是否可用：
    ffmpeg -version
    ffprobe -version


目录建议
========

推荐保持以下目录结构：

    workflow/        render_jianying_like.py 使用的草稿目录
    image/           可作为照片素材目录
    照片/            可作为照片素材目录
    拼接/            concat_videos_fade_1080p.py 默认视频输入目录
    输出/            默认输出目录

说明：
- 根目录下的 ._*.py 是 macOS 伴生文件，不是需要运行的脚本。
- backup/ 目录里是备份脚本，日常使用根目录下这 4 个脚本即可。
