using System.Runtime.InteropServices;
using Concentus;
using Concentus.Oggfile;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;

namespace Recorder;

public static class Program
{
    [STAThread]
    public static int Main(string[] args)
    {
        if (args.Length == 3 && args[0] == "--decode")
        {
            try
            {
                DecodeOggOpus(args[1], args[2]);
                return 0;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(ex.Message);
                return 1;
            }
        }

        WinRT.ComWrappersSupport.InitializeComWrappers();
        Application.Start(_ =>
        {
            var context = new DispatcherQueueSynchronizationContext(DispatcherQueue.GetForCurrentThread());
            SynchronizationContext.SetSynchronizationContext(context);
            _ = new App();
        });
        return 0;
    }

    /// <summary>Decode an Ogg Opus file into a 48 kHz 16-bit PCM WAV without starting WinUI.</summary>
    private static void DecodeOggOpus(string inputPath, string outputPath)
    {
        byte[] raw = File.ReadAllBytes(inputPath);
        int channels = ReadOpusHeadChannels(raw);
        const int sampleRate = 48000;

        using var input = new MemoryStream(raw, writable: false);
        var decoder = OpusCodecFactory.CreateDecoder(sampleRate, channels);
        var ogg = new OpusOggReadStream(decoder, input);

        using var pcm = new MemoryStream();
        while (ogg.HasNextPacket)
        {
            short[]? packet = ogg.DecodeNextPacket();
            if (packet == null || packet.Length == 0) continue;
            var bytes = MemoryMarshal.AsBytes(packet.AsSpan());
            pcm.Write(bytes);
        }

        if (pcm.Length == 0)
            throw new InvalidDataException("Ogg Opus file contained no decoded audio frames.");

        byte[] pcmBytes = pcm.ToArray();
        WriteWav(outputPath, channels, sampleRate, 16, pcmBytes);
    }

    private static int ReadOpusHeadChannels(byte[] data)
    {
        // First Ogg page carries the OpusHead packet: magic "OpusHead" (8 bytes), version (1), channels (1).
        ReadOnlySpan<byte> magic = "OpusHead"u8;
        int idx = data.AsSpan(0, Math.Min(data.Length, 128)).IndexOf(magic);
        if (idx < 0 || idx + 19 > data.Length)
            throw new InvalidDataException("Not an Ogg Opus stream (missing OpusHead).");
        int channels = data[idx + 9];
        if (channels is not (1 or 2))
            throw new InvalidDataException($"Unsupported Opus channel count: {channels}");
        return channels;
    }

    private static void WriteWav(string path, int channels, int sampleRate, int bitsPerSample, byte[] pcm)
    {
        int blockAlign = channels * (bitsPerSample / 8);
        int byteRate = sampleRate * blockAlign;
        using var fs = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None);
        using var bw = new BinaryWriter(fs);
        bw.Write("RIFF"u8);
        bw.Write(36 + pcm.Length);
        bw.Write("WAVE"u8);
        bw.Write("fmt "u8);
        bw.Write(16);
        bw.Write((short)1); // PCM
        bw.Write((short)channels);
        bw.Write(sampleRate);
        bw.Write(byteRate);
        bw.Write((short)blockAlign);
        bw.Write((short)bitsPerSample);
        bw.Write("data"u8);
        bw.Write(pcm.Length);
        bw.Write(pcm);
    }
}
