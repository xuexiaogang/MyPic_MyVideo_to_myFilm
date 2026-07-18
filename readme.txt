曹总视频制作工具说明
====================

更新日期：2026-07-18

本目录是一套本地视频制作工具，主要用于：
- 根据剪映/CapCut 草稿结构近似渲染照片视频。
- 制作照片飞入、停留、飞出的拼贴动画。
- 将原尺寸视频叠加到剪映风格动态背景上。
- 拼接多个视频并添加淡入淡出转场。
- 给成片添加会自动避让人声的背景音乐。

当前共有 6 个 Python 文件，其中 5 个是主要脚本，另有 1 个完全重复的日期备份。


快速开始
========

建议先建立素材和输出目录：

    mkdir -p 照片 拼接 输出

检查环境：

    python3 --version
    python3 -c "import PIL, numpy; print('Pillow/NumPy OK')"
    ffmpeg -version
    ffprobe -version

查看剪映草稿：

    python3 render_jianying_like.py --list-drafts

用前 5 秒低清预览检查照片、背景和草稿效果：

    python3 render_jianying_like.py workflow --media-dir 照片 --audio-file 输入音乐.mp3 --max-seconds 5 --scale 0.5 --preset ultrafast --output 输出/preview_5s.mp4

注意：脚本默认允许覆盖同名输出文件。不要把拼接脚本的输出路径设置成任何一个输入视频。


1. render_jianying_like.py
===========================

作用：读取 workflow/ 里的剪映草稿结构，使用本地照片近似渲染剪映模板效果。

默认行为：
- 草稿来源按 draft/、capcut_draft/、jianying_draft/、workflow/ 的顺序查找。
- 素材目录会从 media/、assets/、素材/、photo/、photos/、image/、images/、照片/ 中查找。
- 如果上述素材目录均不存在，则扫描当前目录。
- 如果已经存在 输出/，默认写入 输出/；否则默认写入 output/。
- 输出默认是 1920x1080、30fps。
- 第一张居中照片默认额外停留 1 秒。
- 丢失的模板照片可以按本地文件名自然顺序替换，例如 1.jpeg、2.jpg、10.jpg 会按 1、2、10 播放。

查看可用草稿：

    python3 render_jianying_like.py --list-drafts

使用 照片/ 中的图片和现有音乐渲染：

    python3 render_jianying_like.py workflow --media-dir 照片 --audio-file 输入音乐.mp3 --output 输出/退休_顺序播放.mp4

渲染 60 秒视频：

    python3 render_jianying_like.py workflow --media-dir 照片 --audio-file 输入音乐.mp3 --duration 60 --output 输出/退休_60秒.mp4

前 50 秒播放照片，之后固定显示最后一张照片：

    python3 render_jianying_like.py workflow --media-dir 照片 --duration 60 --play-seconds 50 --final-photo IMG_2924.PNG --audio-file 输入音乐.mp3 --output 输出/退休_60秒_结尾照片.mp4

在最后一张照片上叠加透明祝福语图片：

    python3 render_jianying_like.py workflow --media-dir 照片 --duration 60 --play-seconds 50 --final-photo IMG_2924.PNG --blessing-image 祝福语.png --audio-file 输入音乐.mp3 --output 输出/退休_60秒_结尾祝福语.mp4

常用参数：
- --media-dir 路径：指定素材目录，可以重复使用。
- --duration 秒数：设置最终视频总时长。
- --max-seconds 秒数：只渲染开头若干秒，适合预览。
- --play-seconds 秒数：到指定时间后切换为最后照片。
- --final-photo 图片：指定最后固定显示的照片。
- --blessing-image 图片：最后照片上居中显示的透明祝福图。
- --first-photo-hold-extra 秒数：第一张照片额外停留时间，默认 1 秒。
- --scale 比例：缩放输出尺寸，预览可用 0.5 或 0.25。
- --audio-file 音频：显式指定背景音乐。
- --no-audio：不输出音频。

实现限制：
- 这是近似渲染器，不是完整的剪映渲染引擎。
- 主要解析视频、照片、贴纸和常用关键帧。
- 剪映效果轨、复杂转场、滤镜和音频效果不能保证完整还原。


2. render_photo_fly_in_out.py
================================

作用：把图片文件夹制作成照片飞入、停留、飞出的分层拼贴视频。

默认行为：
- 优先使用 photos/、images/、照片/，都不存在时扫描当前目录。
- 默认输出到已经存在的 输出/，否则输出到 output/。

使用默认照片目录：

    python3 render_photo_fly_in_out.py --output 输出/照片飞进飞出.mp4

指定照片目录：

    python3 render_photo_fly_in_out.py 照片 --output 输出/照片飞进飞出.mp4

按数字排序并只使用前 10 张：

    python3 render_photo_fly_in_out.py 照片 --sort numeric --limit 10 --output 输出/照片飞进飞出_10张.mp4

快速低清预览：

    python3 render_photo_fly_in_out.py 照片 --limit 5 --scale 0.4 --fps 15 --preset ultrafast --output 输出/照片飞进飞出_预览.mp4

常用参数：
- --limit 数量：限制照片数量，0 表示全部。
- --sort name/numeric/mtime：按名称、数字或修改时间排序。
- --shuffle：打乱顺序。
- --card-duration 秒数：每张照片的运动和停留总时长。
- --stagger 秒数：相邻照片出现的时间间隔。
- --scale 比例：缩放输出尺寸。

render_photo_fly_in_out_20260718.py 与本脚本逐字节完全相同，只是日期备份，日常无需使用。


3. render_video_with_jianying_background.py
================================================

作用：保持前景视频原始像素尺寸，把视频居中叠加到剪映草稿风格背景上。

输出规则：
- 输出时长始终跟随前景视频。
- 前景视频不缩放、不裁剪。
- 输出高度等于前景视频高度。
- 输出宽度至少为 1920；如果前景更宽，则使用前景宽度。
- 草稿背景比前景视频短时，默认循环播放。
- 默认保留前景视频自身的音频。

基本用法：

    python3 render_video_with_jianying_background.py 输入视频.mp4 --output 输出/视频_剪映背景.mp4

背景播放到结尾后停留最后一帧：

    python3 render_video_with_jianying_background.py 输入视频.mp4 --background-mode hold --output 输出/视频_背景定格.mp4

不保留前景视频声音：

    python3 render_video_with_jianying_background.py 输入视频.mp4 --no-audio --output 输出/视频_无声.mp4

指定草稿或素材搜索目录：

    python3 render_video_with_jianying_background.py 输入视频.mp4 workflow --media-dir 素材 --output 输出/视频_指定背景.mp4

常用参数：
- --background-mode loop/hold：循环背景或定格最后一帧，默认 loop。
- --width 数值：输出最小宽度，默认 1920。
- --fps 数值：输出帧率，默认 30。
- --no-audio：移除前景视频音频。
- --crf 数值：H.264 质量，数值越低质量越高，默认 20。
- --preset 名称：编码速度与压缩率设置，默认 medium。

重要限制：
- 输入视频的宽和高必须是偶数，脚本不会为了满足编码要求而缩放前景。
- 本脚本会移除草稿中的 Wi-Fi、电池等贴纸覆盖层。
- 本脚本不会把 media-dir 中的普通照片按顺序替换到草稿照片槽位，只尝试解析草稿明确引用的素材。
- 当前草稿的 44 个唯一素材引用都指向另一台电脑，当前目录中不存在这些文件。因此现阶段输出背景主要是程序合成的金色动态背景，不是原剪映草稿的完整照片和特效背景。


4. concat_videos_fade_1080p.py
==================================

作用：按顺序拼接多个视频，并在片段之间加入视频和音频淡入淡出。

默认行为：
- 优先使用 videos/、clips/、拼接/，都不存在时扫描当前目录。
- 默认输出到已经存在的 输出/，否则输出到 output/。
- 默认 1920x1080、30fps、1 秒 fade 转场。

拼接默认目录：

    python3 concat_videos_fade_1080p.py --output 输出/拼接_淡入淡出_1080p.mp4

指定输入目录：

    python3 concat_videos_fade_1080p.py 拼接 --output 输出/拼接_指定目录.mp4

指定具体顺序：

    python3 concat_videos_fade_1080p.py 拼接/1.mp4 拼接/2.mp4 拼接/3.mp4 --sort given --output 输出/拼接_指定顺序.mp4

使用 1.5 秒转场：

    python3 concat_videos_fade_1080p.py 拼接 --transition 1.5 --output 输出/拼接_1点5秒转场.mp4

常用参数：
- --transition 秒数：转场时长，默认 1 秒。
- --transition-type 类型：FFmpeg xfade 转场类型，默认 fade。
- --sort auto/given/name/numeric/natural/mtime：输入排序方式。
- --fit contain/cover/stretch：视频适配画布方式，默认 contain。
- --width/--height：输出分辨率，默认 1920x1080。
- --no-audio：关闭音频。

安全提示：不要把 --output 设置为任何一个输入视频的路径。


5. add_bgm_ducking.py
========================

作用：给视频添加循环背景音乐。视频长度以输入视频为准；背景音乐会循环并裁剪。原视频声音保留，当原声出现时，背景音乐会自动降低音量。

使用现有音乐：

    python3 add_bgm_ducking.py 输入视频.mp4 输入音乐.mp3 --output 输出/加背景音乐.mp4

使用 music2.mp3，并适当降低基础音量：

    python3 add_bgm_ducking.py 输入视频.mp4 music2.mp3 --music-volume 0.30 --output 输出/加背景音乐_music2.mp4

增强人声避让：

    python3 add_bgm_ducking.py 输入视频.mp4 输入音乐.mp3 --duck-ratio 16 --release 900 --output 输出/加背景音乐_更强避让.mp4

常用参数：
- --music-volume 数值：背景音乐基础音量，默认 0.35。
- --duck-threshold 数值：原视频声音达到多少时触发避让，默认 0.03。
- --duck-ratio 数值：避让强度，越大则有人声时音乐越低，默认 12。
- --attack 毫秒：开始降低音乐的反应时间，默认 20。
- --release 毫秒：原声变安静后音乐恢复时间，默认 650。
- --audio-bitrate：输出 AAC 音频码率，默认 192k。


音乐文件说明
============

输入音乐.mp3
- 时长约 318.51 秒，48kHz 双声道，约 234kbps。
- 平均音量约 -16.6dB，峰值约 -3.1dB。

music1.mp3
- 与 输入音乐.mp3 的 SHA-256 和文件内容完全相同。
- 为避免选择混乱，日常只需保留或使用其中一个文件。

music2.mp3
- 时长约 216.77 秒，48kHz 双声道，约 129kbps。
- 平均音量约 -14.8dB，峰值达到 0dB，比 输入音乐.mp3 更响。
- 混音时建议从 --music-volume 0.25 到 0.30 开始试听。

三个 MP3 均已通过完整解码检查，没有发现损坏。


剪映草稿现状
============

workflow/subdraft/6747FFE2-5C1A-4F4B-9818-375759C25412/draft_content.json 中包含：
- 一个 0 秒的外层复合片段包装。
- 一个名为“复合片段10”的有效内层草稿。
- 有效草稿时长约 72.83 秒，1920x1080，30fps。
- 41 条轨道，共 48 个片段。
- 43 个照片素材记录，对应 40 个唯一照片路径。
- 1 个动态背景视频、2 个贴纸和 1 首草稿音乐。

当前草稿共有 44 个唯一外部素材引用，全部是另一台 Mac 上的 /Users/wjh/... 绝对路径，当前机器上均不存在。

因此：
- render_jianying_like.py 可以使用 --media-dir 中的本地照片替换丢失的模板照片，并用 --audio-file 显式指定音乐。
- render_video_with_jianying_background.py 不会自动替换这些照片，当前主要得到合成金色背景。
- 无法保证与剪映中的原始模板画面完全一致。


依赖环境
========

必需：
- Python 3.9 或更高版本。
- Pillow。
- FFmpeg 和 FFprobe。

推荐：
- NumPy：加速动态背景计算。
- opencv-python/cv2：读取草稿中引用的视频帧。

当前已验证环境：
- Python 3.12.2
- Pillow 10.4.0
- NumPy 2.4.4
- OpenCV 4.12.0
- FFmpeg/FFprobe 位于 /opt/homebrew/bin/


推荐目录结构
============

    workflow/        剪映草稿目录
    照片/            照片素材
    素材/            可选的草稿素材目录
    拼接/            等待拼接的视频
    输出/            生成的视频
    输入音乐.mp3     主背景音乐
    music2.mp3       可选背景音乐

当前目录尚未包含 照片/、拼接/、输入视频或输出视频，需要加入实际素材后才能完成端到端渲染。


文件维护说明
============

- render_photo_fly_in_out_20260718.py 与 render_photo_fly_in_out.py 完全相同，可视为备份。
- music1.mp3 与 输入音乐.mp3 完全相同。
- readme 中的日常命令统一使用 render_photo_fly_in_out.py 和 输入音乐.mp3。
- ._*.py 是 macOS 伴生文件，不是需要运行的脚本。
- 建议后续增加 requirements.txt，便于在其他机器上复现 Python 环境。
