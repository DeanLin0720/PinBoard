"""圖片文字辨識：使用 Windows 內建的 OCR（Windows.Media.Ocr），透過 PowerShell 執行，不需另外安裝套件。"""
from __future__ import annotations

import base64
import re
import sys
from collections import deque

from PySide6.QtCore import QObject, QProcess, Signal
from shiboken6 import isValid

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) {
    $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op))
    $task.Wait() | Out-Null
    $task.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$max = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension
if ($bitmap.PixelWidth -gt $max -or $bitmap.PixelHeight -gt $max) {
    $scale = [Math]::Min($max / $bitmap.PixelWidth, $max / $bitmap.PixelHeight)
    $tf = New-Object Windows.Graphics.Imaging.BitmapTransform
    $tf.ScaledWidth = [uint32][Math]::Floor($bitmap.PixelWidth * $scale)
    $tf.ScaledHeight = [uint32][Math]::Floor($bitmap.PixelHeight * $scale)
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync($bitmap.BitmapPixelFormat, $bitmap.BitmapAlphaMode, $tf,
        [Windows.Graphics.Imaging.ExifOrientationMode]::RespectExifOrientation,
        [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { [Console]::Error.WriteLine('NO_ENGINE'); exit 2 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach ($line in $result.Lines) { [Console]::WriteLine($line.Text) }
"""

_CJK = r"[⺀-鿿豈-﫿＀-￯　-〿]"
_CJK_GAP = re.compile(rf"(?<={_CJK})[ \t]+(?={_CJK})")


def clean_text(raw: str) -> str:
    """Windows OCR 會在中日文字之間加空白：去掉，並移除空行前後的多餘空白。"""
    lines = [_CJK_GAP.sub("", ln.strip()) for ln in raw.replace("\r\n", "\n").split("\n")]
    return "\n".join(ln for ln in lines if ln)


def available() -> bool:
    return sys.platform == "win32"


class OcrRunner(QObject):
    """一次辨識一張圖（排隊處理），完成後送出 finished(key, 文字, 錯誤訊息)。"""
    finished = Signal(object, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._queue: deque[tuple[object, str]] = deque()
        self._proc: QProcess | None = None
        self._current = None

    def busy_with(self, key) -> bool:
        return self._current == key or any(k == key for k, _ in self._queue)

    def recognize(self, key, path: str) -> None:
        if self.busy_with(key):
            return
        self._queue.append((key, path))
        if self._proc is None:
            self._next()

    def _next(self) -> None:
        if not self._queue:
            self._current = None
            return
        key, path = self._queue.popleft()
        self._current = key
        script = "$Path = '" + path.replace("'", "''") + "'\n" + _SCRIPT
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        proc = QProcess(self)
        proc.setProgram("powershell")
        proc.setArguments(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc])
        proc.finished.connect(lambda code, _status, p=proc, k=key: self._done(p, k, code))
        proc.errorOccurred.connect(lambda _err, p=proc, k=key: self._failed(p, k))
        self._proc = proc
        proc.start()

    def _failed(self, proc: QProcess, key) -> None:
        if self._proc is not proc or not isValid(proc) or not isValid(self):
            return   # 關閉程式時 QProcess 已先被銷毀
        if proc.state() == QProcess.ProcessState.NotRunning:
            self._proc = None
            proc.deleteLater()
            self.finished.emit(key, "", "無法執行 Windows 文字辨識")
            self._next()

    def _done(self, proc: QProcess, key, code: int) -> None:
        if self._proc is not proc or not isValid(proc) or not isValid(self):
            return   # 關閉程式時 QProcess 已先被銷毀
        out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
        err = bytes(proc.readAllStandardError()).decode("utf-8", "replace")
        self._proc = None
        proc.deleteLater()
        if code != 0:
            msg = ("這台電腦沒有可用的文字辨識語言（Windows 設定 → 時間與語言 → 語言，安裝語言時勾選 OCR）"
                   if "NO_ENGINE" in err else "文字辨識失敗")
            self.finished.emit(key, "", msg)
        else:
            self.finished.emit(key, clean_text(out), "")
        self._next()
