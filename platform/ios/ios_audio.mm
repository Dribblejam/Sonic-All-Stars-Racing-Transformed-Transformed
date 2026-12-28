// iOS audio output for the OpenSL ES shim (runtime/audio_sink.h), the counterpart of
// platform/desktop/audio_wasapi.cpp: a RemoteIO AudioUnit pulls from a ring buffer that write() fills; write()
// blocks while the ring is full, which paces the game's audio thread (Wwise: 48 kHz, 16-bit stereo).
// Audio session: SoloAmbient (respects the silent switch, stops other apps' audio). Interruptions (calls,
// Siri) stop the unit; it is restarted when the interruption ends.
#import <AVFoundation/AVFoundation.h>
#import <AudioToolbox/AudioToolbox.h>

#include <algorithm>
#include <condition_variable>
#include <cstring>
#include <memory>
#include <mutex>
#include <vector>

#include "audio_sink.h"
#include "ios_platform.h"

namespace {

constexpr double kRingMs = 60;  // ring buffer length; the unit pulls ~5-20 ms at a time

class RemoteIoSink;
RemoteIoSink* g_sink = nullptr;  // for the interruption observer

class RemoteIoSink : public guest::AudioSink {
public:
    ~RemoteIoSink() override {
        if (unit_) {
            AudioOutputUnitStop(unit_);
            AudioComponentInstanceDispose(unit_);
        }
        if (g_sink == this) g_sink = nullptr;
    }

    bool open(int rate, int channels, int bits, std::string* err) {
        if (bits != 16) { *err = "only 16-bit PCM is supported"; return false; }
        channels_ = channels;
        frame_bytes_ = (size_t)channels * 2;
        ring_.assign((size_t)(rate * kRingMs / 1000.0) * frame_bytes_, 0);
        AVAudioSession* s = [AVAudioSession sharedInstance];
        NSError* e = nil;
        [s setCategory:AVAudioSessionCategorySoloAmbient error:&e];
        [s setPreferredSampleRate:rate error:nil];
        [s setPreferredIOBufferDuration:0.005 error:nil];
        [s setActive:YES error:&e];
        AudioComponentDescription d{};
        d.componentType = kAudioUnitType_Output;
        d.componentSubType = kAudioUnitSubType_RemoteIO;
        d.componentManufacturer = kAudioUnitManufacturer_Apple;
        AudioComponent comp = AudioComponentFindNext(nullptr, &d);
        if (!comp || AudioComponentInstanceNew(comp, &unit_) != noErr) { *err = "RemoteIO unavailable"; return false; }
        AudioStreamBasicDescription f{};
        f.mSampleRate = rate;
        f.mFormatID = kAudioFormatLinearPCM;
        f.mFormatFlags = kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked;
        f.mChannelsPerFrame = (UInt32)channels;
        f.mBitsPerChannel = 16;
        f.mBytesPerFrame = (UInt32)frame_bytes_;
        f.mFramesPerPacket = 1;
        f.mBytesPerPacket = (UInt32)frame_bytes_;
        if (AudioUnitSetProperty(unit_, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Input, 0, &f, sizeof f) != noErr) {
            *err = "RemoteIO rejected the stream format";
            return false;
        }
        AURenderCallbackStruct cb{render, this};
        AudioUnitSetProperty(unit_, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0, &cb, sizeof cb);
        if (AudioUnitInitialize(unit_) != noErr || AudioOutputUnitStart(unit_) != noErr) { *err = "RemoteIO failed to start"; return false; }
        rate_ = rate;
        g_sink = this;
        return true;
    }

    bool write(const void* pcm, uint32_t frames) override {
        const uint8_t* src = (const uint8_t*)pcm;
        size_t bytes = (size_t)frames * frame_bytes_;
        std::unique_lock<std::mutex> lk(mu_);
        queued_sum_ms_ += fill_ * 1000.0 / (rate_ * frame_bytes_);
        ++writes_;
        while (bytes) {
            cv_.wait_for(lk, std::chrono::milliseconds(50), [&] { return fill_ < ring_.size(); });
            if (fill_ >= ring_.size()) {  // unit stopped (interruption): drop rather than block the game forever
                stats_.frames_written += bytes / frame_bytes_;
                return true;
            }
            size_t n = std::min(bytes, ring_.size() - fill_);
            for (size_t i = 0; i < n; ++i) ring_[(head_ + fill_ + i) % ring_.size()] = src[i];
            fill_ += n;
            src += n;
            bytes -= n;
        }
        stats_.frames_written += frames;
        return true;
    }

    guest::AudioSinkStats stats() const override {
        std::lock_guard<std::mutex> lk(mu_);
        guest::AudioSinkStats s = stats_;
        s.device_buffer_ms = kRingMs;
        s.mean_queued_ms = writes_ ? queued_sum_ms_ / writes_ : 0;
        return s;
    }

    void restart() {
        [[AVAudioSession sharedInstance] setActive:YES error:nil];
        AudioOutputUnitStart(unit_);
    }

private:
    static OSStatus render(void* self_, AudioUnitRenderActionFlags*, const AudioTimeStamp*, UInt32, UInt32 frames, AudioBufferList* io) {
        RemoteIoSink* self = (RemoteIoSink*)self_;
        uint8_t* dst = (uint8_t*)io->mBuffers[0].mData;
        size_t want = (size_t)frames * self->frame_bytes_;
        std::unique_lock<std::mutex> lk(self->mu_, std::try_to_lock);  // never block the real-time thread
        size_t n = lk.owns_lock() ? std::min(want, self->fill_) : 0;
        for (size_t i = 0; i < n; ++i) dst[i] = self->ring_[(self->head_ + i) % self->ring_.size()];
        if (n) {
            self->head_ = (self->head_ + n) % self->ring_.size();
            self->fill_ -= n;
        }
        if (n < want) {
            std::memset(dst + n, 0, want - n);
            if (lk.owns_lock() && self->stats_.frames_written) ++self->stats_.underruns;
        }
        if (lk.owns_lock()) {
            lk.unlock();
            self->cv_.notify_one();
        }
        return noErr;
    }

    AudioComponentInstance unit_ = nullptr;
    int channels_ = 2, rate_ = 48000;
    size_t frame_bytes_ = 4;
    std::vector<uint8_t> ring_;
    size_t head_ = 0, fill_ = 0;
    mutable std::mutex mu_;
    std::condition_variable cv_;
    guest::AudioSinkStats stats_;
    double queued_sum_ms_ = 0;
    uint64_t writes_ = 0;
};

std::unique_ptr<guest::AudioSink> create(int rate, int channels, int bits, std::string* err) {
    auto s = std::make_unique<RemoteIoSink>();
    if (!s->open(rate, channels, bits, err)) return nullptr;
    return s;
}

}  // namespace

namespace ios {
void install_audio_output() {
    guest::set_audio_sink_factory(create);
    [[NSNotificationCenter defaultCenter] addObserverForName:AVAudioSessionInterruptionNotification object:nil queue:nil
        usingBlock:^(NSNotification* n) {
            NSUInteger type = [n.userInfo[AVAudioSessionInterruptionTypeKey] unsignedIntegerValue];
            if (type == AVAudioSessionInterruptionTypeEnded && g_sink) g_sink->restart();
        }];
}
}  // namespace ios
