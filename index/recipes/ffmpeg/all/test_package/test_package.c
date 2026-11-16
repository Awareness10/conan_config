#include <stdio.h>
#include <string.h>

#include <libavcodec/avcodec.h>
#include <libavfilter/avfilter.h>
#include <libavformat/avformat.h>
#include <libavutil/imgutils.h>
#include <libswresample/swresample.h>
#include <libswscale/swscale.h>

/* Checks the license the libraries report, encodes 5 frames with FFmpeg's own
 * MPEG-4 encoder and decodes them again, and uses each of the other libraries. */

static int decode_all(AVCodecContext *dec, AVPacket *pkt, AVFrame *frame) {
    int n = 0;
    if (avcodec_send_packet(dec, pkt) < 0)
        return -1;
    while (avcodec_receive_frame(dec, frame) == 0)
        n++;
    return n;
}

static int round_trip(void) {
    const AVCodec *enc_codec = avcodec_find_encoder(AV_CODEC_ID_MPEG4);
    const AVCodec *dec_codec = avcodec_find_decoder(AV_CODEC_ID_MPEG4);
    if (!enc_codec || !dec_codec)
        return -1;
    AVCodecContext *enc = avcodec_alloc_context3(enc_codec);
    enc->width = 64;
    enc->height = 48;
    enc->pix_fmt = AV_PIX_FMT_YUV420P;
    enc->time_base = (AVRational){1, 25};
    AVCodecContext *dec = avcodec_alloc_context3(dec_codec);
    if (avcodec_open2(enc, enc_codec, NULL) < 0 || avcodec_open2(dec, dec_codec, NULL) < 0)
        return -1;

    AVFrame *frame = av_frame_alloc(), *out = av_frame_alloc();
    AVPacket *pkt = av_packet_alloc();
    frame->format = enc->pix_fmt;
    frame->width = enc->width;
    frame->height = enc->height;
    av_frame_get_buffer(frame, 0);
    int decoded = 0;
    for (int i = 0; i <= 5; i++) {
        AVFrame *in = NULL; /* the 6th pass flushes the encoder */
        if (i < 5) {
            av_frame_make_writable(frame);
            for (int p = 0; p < 3; p++)
                memset(frame->data[p], 16 * i + 32 * p, frame->linesize[p] * (p ? 24 : 48));
            frame->pts = i;
            in = frame;
        }
        avcodec_send_frame(enc, in);
        while (avcodec_receive_packet(enc, pkt) == 0) {
            decoded += decode_all(dec, pkt, out);
            av_packet_unref(pkt);
        }
    }
    decoded += decode_all(dec, NULL, out); /* flush the decoder */

    av_packet_free(&pkt);
    av_frame_free(&frame);
    av_frame_free(&out);
    avcodec_free_context(&enc);
    avcodec_free_context(&dec);
    return decoded;
}

int main(int argc, char **argv) {
    int ok = 1;
    printf("FFmpeg %s\n", av_version_info());

    const char *licenses[] = {avutil_license(),   avcodec_license(),    avformat_license(),
                              avfilter_license(), swscale_license(),    swresample_license()};
    for (size_t i = 0; i < sizeof(licenses) / sizeof(*licenses); i++)
        if (strncmp(licenses[i], "LGPL", 4) != 0) {
            fprintf(stderr, "not LGPL: %s\n", licenses[i]);
            ok = 0;
        }
    const char *config = avcodec_configuration();
    if (strstr(config, "--enable-gpl") || strstr(config, "--enable-nonfree")) {
        fprintf(stderr, "configured with GPL or non-free parts: %s\n", config);
        ok = 0;
    }
    printf("license: %s\n", avcodec_license());

    int frames = round_trip();
    printf("mpeg4 round trip: %d frames\n", frames);
    if (frames != 5)
        ok = 0;

    const char *decoders[] = {"h264", "hevc", "vp9", "aac", "mp3", "opus", "vorbis"};
    for (size_t i = 0; i < sizeof(decoders) / sizeof(*decoders); i++) {
        int found = avcodec_find_decoder_by_name(decoders[i]) != NULL;
        printf("%-7s %s\n", decoders[i], found ? "yes" : "no");
        if (!found)
            ok = 0;
    }

    /* with_dav1d (argv[1]): software AV1 through libdav1d. */
    if (argc > 1 && strcmp(argv[1], "True") == 0) {
        const AVCodec *av1 = avcodec_find_decoder_by_name("libdav1d");
        AVCodecContext *ctx = av1 ? avcodec_alloc_context3(av1) : NULL;
        int opened = ctx && avcodec_open2(ctx, av1, NULL) == 0;
        printf("libdav1d %s\n", opened ? "yes" : "no");
        avcodec_free_context(&ctx);
        if (!opened)
            ok = 0;
    }

    /* avformat, avfilter, swscale, swresample. */
    struct SwsContext *sws = sws_getContext(64, 48, AV_PIX_FMT_YUV420P, 32, 24,
                                            AV_PIX_FMT_RGB24, SWS_BILINEAR, NULL, NULL, NULL);
    SwrContext *swr = swr_alloc();
    int others = av_guess_format("mp4", NULL, NULL) && avfilter_get_by_name("scale") && sws && swr;
    printf("avformat/avfilter/swscale/swresample: %s\n", others ? "yes" : "no");
    if (!others)
        ok = 0;
    sws_freeContext(sws);
    swr_free(&swr);
    return ok ? 0 : 1;
}
