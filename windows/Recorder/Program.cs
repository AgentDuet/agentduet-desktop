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
        Application.Start(p =>
        {
            var context = new DispatcherQueueSynchronizationContext(DispatcherQueue.GetForCurrentThread());
            SynchronizationContext.SetSynchronizationContext(context);
            new App();
        });
        return 0;
    }

    /// <summary>Stream-decode an Ogg Opus file to a 48 kHz 16-bit PCM WAV with constant memory.</summary>
    private static void DecodeOggOpus(string inputPath, string outputPath)
    {
        using var input = File.OpenRead(inputPath);
        int channels = ReadOpusHeadChannels(input);
        input.Position = 0;
        const int sampleRate = 48000;
        const short bitsPerSample = 16;

        var decoder = OpusCodecFactory.CreateDecoder(sampleRate, channels);
        var ogg = new OpusOggReadStream(decoder, input);

        long totalPcmBytes = 0;
        using (var fs = new FileStream(outputPath, FileMode.Create, FileAccess.Write, FileShare.None))
        using (var bw = new BinaryWriter(fs))
        {
            // Write placeholder 44-byte WAV header, stream PCM directly to disk, then patch sizes.
            WriteWavHeader(bw, channels, sampleRate, bitsPerSample, 0);
            while (ogg.HasNextPacket)
            {
                short[]? packet = ogg.DecodeNextPacket();
                if (packet == null || packet.Length == 0) continue;
                var bytes = MemoryMarshal.AsBytes(packet.AsSpan());
                fs.Write(bytes);
                totalPcmBytes += bytes.Length;
                if (totalPcmBytes > int.MaxValue - 36)
                    throw new InvalidDataException("Decoded WAV exceeds 2 GB RIFF limit.");
            }
            if (totalPcmBytes == 0)
                throw new InvalidDataException("Ogg Opus file contained no decoded audio frames.");

            bw.Flush();
            fs.Position = 0;
            WriteWavHeader(bw, channels, sampleRate, bitsPerSample, (int)totalPcmBytes);
        }
    }

    private static int ReadOpusHeadChannels(Stream input)
    {
        byte[] head = new byte[128];
        int read = input.Read(head, 0, head.Length);
        ReadOnlySpan<byte> magic = "OpusHead"u8;
        int idx = head.AsSpan(0, read).IndexOf(magic);
        if (idx < 0 || idx + 19 > read)
            throw new InvalidDataException("Not an Ogg Opus stream (missing OpusHead).");
        int channels = head[idx + 9];
        if (channels is not (1 or 2))
            throw new InvalidDataException($"Unsupported Opus channel count: {channels}");
        return channels;
    }

    private static void WriteWavHeader(BinaryWriter bw, int channels, int sampleRate, short bitsPerSample, int pcmBytes)
    {
        short blockAlign = (short)(channels * (bitsPerSample / 8));
        int byteRate = sampleRate * blockAlign;
        bw.Write("RIFF"u8);
        bw.Write(36 + pcmBytes);
        bw.Write("WAVE"u8);
        bw.Write("fmt "u8);
        bw.Write(16);
        bw.Write((short)1); // PCM
        bw.Write((short)channels);
        bw.Write(sampleRate);
        bw.Write(byteRate);
        bw.Write(blockAlign);
        bw.Write(bitsPerSample);
        bw.Write("data"u8);
        bw.Write(pcmBytes);
    }
}
