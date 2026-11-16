#include <stdio.h>

#include <dav1d/dav1d.h>

/* Opens and closes a decoder: the library links, initializes and reports its
 * version. (Decoding real AV1 is tested through FFmpeg's test package.) */
int main(void) {
    printf("dav1d %s\n", dav1d_version());
    Dav1dSettings settings;
    dav1d_default_settings(&settings);
    Dav1dContext *ctx = NULL;
    if (dav1d_open(&ctx, &settings) < 0) {
        fprintf(stderr, "dav1d_open failed\n");
        return 1;
    }
    dav1d_close(&ctx);
    printf("decoder opened and closed\n");
    return 0;
}
