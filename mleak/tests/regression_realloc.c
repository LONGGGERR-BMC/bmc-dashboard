#include <errno.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/*
 * Long-running target used by the review regression runner. It performs both
 * realloc cases and exposes the resulting pointers on a stable line.
 */
int main(void)
{
    char *pcOriginal = NULL;
    char *pcReallocated = NULL;

    pcOriginal = malloc(128);
    if (pcOriginal == NULL)
    {
        return 1;
    }
    memset(pcOriginal, 'A', 128);

    pcReallocated = realloc(pcOriginal, 512);
    if (pcReallocated == NULL)
    {
        free(pcOriginal);
        return 2;
    }
    memset(pcReallocated, 'B', 512);

    pcReallocated = realloc(pcReallocated, 64);
    if (pcReallocated == NULL)
    {
        return 3;
    }
    memset(pcReallocated, 'C', 64);

    /* A failed realloc must preserve the old allocation. */
    errno = 0;
    if (realloc(pcReallocated, SIZE_MAX) != NULL)
    {
        free(pcReallocated);
        return 4;
    }

    printf("REALLOC_ALIVE ptr=%p size=64\n", (void *)pcReallocated);
    fflush(stdout);

    sleep(30);
    free(pcReallocated);
    return 0;
}
