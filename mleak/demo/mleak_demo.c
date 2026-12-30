/*
 * mleak_demo.c - example of the report interface of the mleak library.
 *
 * Build and run:
 *   make && ./demo/mleak_demo
 */
//lijielong_BMC_20261209 +, add demo of the mleak report interface.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "mleak.h"

static char *g_pcLeakedBuffer = NULL;

static void FillCache(void)
{
    char *pcBuffer = (char *)malloc(512);

    memset(pcBuffer, 0, 512);
    g_pcLeakedBuffer = pcBuffer;
    printf("mleak_demo: cache at %p, first byte %d\n", (void *)pcBuffer, (int)pcBuffer[0]);
}

int main(void)
{
    char *pcTempBuffer = (char *)malloc(64);

    memset(pcTempBuffer, 0, 64);
    printf("mleak_demo: temp buffer at %p\n", (void *)pcTempBuffer);
    free(pcTempBuffer);

    FillCache();

    printf("mleak_demo: report on request\n");
    mleak_report_live();

    printf("mleak_demo: statistics\n");
    mleak_report_stats();

    return 0;
}
