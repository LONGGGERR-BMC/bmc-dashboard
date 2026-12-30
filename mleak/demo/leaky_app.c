/*
 * leaky_app.c - test program with two memory leaks.
 *
 * The program does not use the mleak library, so it can be started with the
 * library preloaded:
 *   LD_PRELOAD=./libmleak.so ./leaky_app
 */
//lijielong_BMC_20261209 +, add leak test program.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char *g_pcSensorCache = NULL;
static char *g_pcTempBuffer = NULL;

__attribute__((noinline)) static void FillSensorCache(void)
{
    char *pcBuffer = (char *)malloc(256);

    memset(pcBuffer, 0, 256);
    g_pcSensorCache = pcBuffer;
    printf("leaky_app: sensor cache at %p\n", (void *)pcBuffer);
}

__attribute__((noinline)) static void FillTempBuffer(void)
{
    char *pcBuffer = (char *)calloc(4, 64);

    memset(pcBuffer, 0, 256);
    g_pcTempBuffer = pcBuffer;
    printf("leaky_app: temp buffer at %p\n", (void *)pcBuffer);
}

/* The buffer of this function is released, it must not show up in the report. */
__attribute__((noinline)) static void UseTemporaryBuffer(void)
{
    char *pcBuffer = (char *)malloc(128);

    memset(pcBuffer, 0, 128);
    pcBuffer = (char *)realloc(pcBuffer, 512);
    memset(pcBuffer, 0, 512);
    printf("leaky_app: temporary buffer at %p\n", (void *)pcBuffer);
    free(pcBuffer);
}

/* The aligned buffer of this function is released as well. */
__attribute__((noinline)) static void UseAlignedBuffer(void)
{
    void *pvBuffer = NULL;
    int iResult = 0;

    iResult = posix_memalign(&pvBuffer, 64, 256);
    if (iResult == 0)
    {
        memset(pvBuffer, 0, 256);
        printf("leaky_app: aligned buffer at %p\n", pvBuffer);
        free(pvBuffer);
    }
}

int main(void)
{
    UseTemporaryBuffer();
    UseAlignedBuffer();

    FillSensorCache();
    FillTempBuffer();

    return 0;
}
