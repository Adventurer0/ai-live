$ErrorActionPreference = "Stop"
# Text is passed on standard input. This helper never plays through the speakers.
Add-Type -AssemblyName System.Speech
$payload = [Console]::ReadLine()
if (-not $payload -or $payload.Length -gt 4096) { exit 2 }
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($payload))
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
$memory = New-Object IO.MemoryStream
try {
    $cn = $voice.GetInstalledVoices() |
        Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq "zh-CN" } |
        Select-Object -First 1
    if (-not $cn) { exit 3 }
    $voice.SelectVoice($cn.VoiceInfo.Name)
    # Request raw S16LE PCM at the engine's native rate. No child converter or disk file.
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(
        16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono)
    $voice.SetOutputToAudioStream($memory, $format)
    $voice.Speak($text)
    $voice.SetOutputToNull()
    $raw = $memory.ToArray()
    if ($raw.Length -lt 3200 -or $raw.Length -gt 3840000 -or $raw.Length % 2) { exit 4 }
    $output = [IO.BinaryWriter]::new([Console]::OpenStandardOutput())
    $output.Write([Text.Encoding]::ASCII.GetBytes("RIFF"))
    $output.Write([int]($raw.Length + 36))
    $output.Write([Text.Encoding]::ASCII.GetBytes("WAVEfmt "))
    $output.Write([int]16)
    $output.Write([int16]1)
    $output.Write([int16]1)
    $output.Write([int]16000)
    $output.Write([int]32000)
    $output.Write([int16]2)
    $output.Write([int16]16)
    $output.Write([Text.Encoding]::ASCII.GetBytes("data"))
    $output.Write([int]$raw.Length)
    $output.Write($raw)
    $output.Flush()
} finally {
    $voice.Dispose()
    $memory.Dispose()
}
