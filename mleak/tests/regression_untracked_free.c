#include <stdio.h>
#include <stdlib.h>

static char g_acStaticBuffer[128];

int main(void)
{
    char *pBase = (char *)malloc(256);

    if (pBase == NULL)
    {
        return 2;
    }

    /* Simulate a pool interior pointer. Under the diagnostic policy this must
       be ignored instead of being forwarded to libc free(). */
    free(pBase + 16);

    /* Simulate a static/untracked pointer. */
    free(&g_acStaticBuffer[8]);

    /* The original block is still tracked and must be releasable normally. */
    free(pBase);
    return 0;
}
