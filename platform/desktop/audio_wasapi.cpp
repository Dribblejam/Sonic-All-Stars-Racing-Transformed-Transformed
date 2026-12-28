// Desktop audio output: WASAPI shared mode on the default render device. The game's PCM format
// (48 kHz, 16-bit stereo for Wwise) is passed through; Windows converts it to the mix format
// (AUTOCONVERTPCM). write() blocks until the device buffer has room, which paces the game's audio thread.
#include <memory>
#include <string>

#include "audio_sink.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <audioclient.h>
#include <mmdeviceapi.h>

#include <algorithm>
#include <cstdio>
#include <cstring>

namespace {

constexpr REFERENCE_TIME kBufferDuration = 400000;  // 40 ms device buffer (100 ns units)

template <class T>
void release(T*& p) {
    if (p) p->Release();
    p = nullptr;
}

class WasapiSink : public guest::AudioSink {
public:
    ~WasapiSink() override {
        if (client_) client_->Stop();
        release(render_);
        release(client_);
        release(device_);
        if (com_) CoUninitialize();
    }

    bool open(int rate, int channels, int bits, std::string* err) {
        HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        com_ = SUCCEEDED(hr);
        IMMDeviceEnumerator* en = nullptr;
        hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, __uuidof(IMMDeviceEnumerator), (void**)&en);
        if (FAILED(hr)) return fail(err, "MMDeviceEnumerator", hr);
        hr = en->GetDefaultAudioEndpoint(eRender, eConsole, &device_);
        en->Release();
        if (FAILED(hr)) return fail(err, "no default audio output device", hr);
        hr = device_->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, (void**)&client_);
        if (FAILED(hr)) return fail(err, "IAudioClient", hr);
        WAVEFORMATEX wf{};
        wf.wFormatTag = WAVE_FORMAT_PCM;
        wf.nChannels = (WORD)channels;
        wf.nSamplesPerSec = (DWORD)rate;
        wf.wBitsPerSample = (WORD)bits;
        wf.nBlockAlign = (WORD)(channels * bits / 8);
        wf.nAvgBytesPerSec = wf.nSamplesPerSec * wf.nBlockAlign;
        hr = client_->Initialize(AUDCLNT_SHAREMODE_SHARED,
                                 AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
                                 kBufferDuration, 0, &wf, nullptr);
        if (FAILED(hr)) return fail(err, "IAudioClient::Initialize", hr);
        hr = client_->GetBufferSize(&buffer_frames_);
        if (FAILED(hr)) return fail(err, "GetBufferSize", hr);
        hr = client_->GetService(__uuidof(IAudioRenderClient), (void**)&render_);
        if (FAILED(hr)) return fail(err, "IAudioRenderClient", hr);
        REFERENCE_TIME latency = 0;
        client_->GetStreamLatency(&latency);
        frame_bytes_ = (uint32_t)wf.nBlockAlign;
        rate_ = rate;
        stats_.device_buffer_ms = buffer_frames_ * 1000.0 / rate;
        stats_.stream_latency_ms = latency / 10000.0;
        return true;
    }

    bool write(const void* pcm, uint32_t frames) override {
        const uint8_t* src = (const uint8_t*)pcm;
        while (frames > 0) {
            UINT32 padding = 0;
            if (FAILED(client_->GetCurrentPadding(&padding))) return false;
            if (started_ && padding == 0) ++stats_.underruns;  // the device ran dry before this write
            if (started_) {
                padding_sum_ += padding;
                ++padding_n_;
                stats_.mean_queued_ms = padding_sum_ * 1000.0 / padding_n_ / rate_;
            }
            UINT32 room = buffer_frames_ - padding;
            if (room == 0) {
                // wait about a quarter of the buffer, then look again
                Sleep(std::max<DWORD>(1, (DWORD)(buffer_frames_ * 250 / (uint32_t)rate_)));
                continue;
            }
            UINT32 n = std::min(room, frames);
            BYTE* dst = nullptr;
            if (FAILED(render_->GetBuffer(n, &dst))) return false;
            std::memcpy(dst, src, (size_t)n * frame_bytes_);
            if (FAILED(render_->ReleaseBuffer(n, 0))) return false;
            src += (size_t)n * frame_bytes_;
            frames -= n;
            stats_.frames_written += n;
            if (!started_ && stats_.frames_written >= buffer_frames_ / 2) {  // start once half full
                if (FAILED(client_->Start())) return false;
                started_ = true;
            }
        }
        return true;
    }

    guest::AudioSinkStats stats() const override { return stats_; }

private:
    bool fail(std::string* err, const char* what, HRESULT hr) {
        char buf[128];
        std::snprintf(buf, sizeof buf, "%s (HRESULT 0x%08lx)", what, (unsigned long)hr);
        *err = buf;
        return false;
    }

    bool com_ = false, started_ = false;
    IMMDevice* device_ = nullptr;
    IAudioClient* client_ = nullptr;
    IAudioRenderClient* render_ = nullptr;
    UINT32 buffer_frames_ = 0;
    uint32_t frame_bytes_ = 4;
    int rate_ = 48000;
    uint64_t padding_sum_ = 0, padding_n_ = 0;
    guest::AudioSinkStats stats_;
};

std::unique_ptr<guest::AudioSink> create(int rate, int channels, int bits, std::string* err) {
    auto s = std::make_unique<WasapiSink>();
    if (!s->open(rate, channels, bits, err)) return nullptr;
    return s;
}

}  // namespace

void install_audio_output() { guest::set_audio_sink_factory(create); }
#else
void install_audio_output() {}
#endif
