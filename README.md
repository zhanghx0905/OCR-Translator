# VN OCR Translator

一个轻量的视觉小说/游戏 OCR 翻译工具。它截取你手动画框圈定的屏幕区域，用 Windows OCR 识别英文对白，再用 Google/Bing 免费网页翻译接口翻译成简体中文。

它不注入游戏、不读取进程、不枚举窗口；只翻译当前屏幕上可见的画框内容。

## 启动

双击：

```text
C:\Users\zhx09\Desktop\RenPyRealtimeTranslator\start_ocr_gui.cmd
```

或命令行：

```powershell
python C:\Users\zhx09\Desktop\RenPyRealtimeTranslator\gui_ocr_translator.py
```

## 使用

1. 让游戏英文对白区域保持可见，不要被其他窗口遮挡。
2. 点 `画框选择范围`，拖拽框住对白区域。
3. 选择翻译接口，默认 `Google fast`。
4. 点 `单次识别` 确认预览只包含对白。
5. 点 `开始监控`。

默认每 `0.5` 秒检查一次画面。画面几乎不变时会跳过 OCR，且不会并发堆积任务。

## 质量选项

- `上下文条数`：默认 `3`，用最近对白改善人名、代词和语气连续性；设为 `0` 可关闭。
- `清空上下文`：换场景、换人物或 OCR 误识别后使用。
- 角色名保护：识别到“角色名 + 对白”格式时，保留角色名，只翻译对白。

## 限制

- OCR 只能识别当前屏幕可见内容；游戏被遮挡或最小化时无法后台翻译。
- Google/Bing 网页接口免费但非正式，可能随网页改版变化。
- 上下文翻译会增加请求长度，可能略慢。
