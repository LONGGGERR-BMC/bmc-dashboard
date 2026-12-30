#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ALIGNED_BLOCK_COUNT 256
#define ALIGNED_TEST_SIZE   65536UL

/*
 * Overflow checks must reject allocations whose tracker header and alignment
 * would wrap size_t. The aligned loop also exercises the hash distribution
 * with many 64 KiB aligned addresses, which used to collapse into one bucket.
 */
int main(void)
{
    void *apAligned[ALIGNED_BLOCK_COUNT];
    void *pPtr = NULL;
    int iFailures = 0;
    int iIndex = 0;

    memset(apAligned, 0, sizeof(apAligned));

    errno = 0;
    pPtr = malloc(SIZE_MAX);
    if (pPtr != NULL)
    {
        free(pPtr);
        iFailures++;
    }

    errno = 0;
    pPtr = calloc(SIZE_MAX, 2);
    if (pPtr != NULL)
    {
        free(pPtr);
        iFailures++;
    }

    errno = 0;
    pPtr = malloc((SIZE_MAX / 2) + 1);
    if (pPtr != NULL)
    {
        free(pPtr);
        iFailures++;
    }

    errno = 0;
    if (posix_memalign(&pPtr, 4096, SIZE_MAX - 127) == 0)
    {
        free(pPtr);
        iFailures++;
    }

    for (iIndex = 0; iIndex < ALIGNED_BLOCK_COUNT; iIndex++)
    {
        size_t uiSize = 64 + (size_t)(iIndex % 512);
        if (0 != posix_memalign(&apAligned[iIndex], ALIGNED_TEST_SIZE, uiSize))
        {
            iFailures++;
            continue;
        }
        if (((uintptr_t)apAligned[iIndex] % ALIGNED_TEST_SIZE) != 0)
        {
            iFailures++;
        }
        memset(apAligned[iIndex], iIndex & 0xff, uiSize);
    }

    for (iIndex = 0; iIndex < ALIGNED_BLOCK_COUNT; iIndex += 2)
    {
        free(apAligned[iIndex]);
        apAligned[iIndex] = NULL;
    }

    for (iIndex = 1; iIndex < ALIGNED_BLOCK_COUNT; iIndex += 2)
    {
        if (apAligned[iIndex] == NULL)
        {
            continue;
        }
        if (((uintptr_t)apAligned[iIndex] % ALIGNED_TEST_SIZE) != 0)
        {
            iFailures++;
        }
        ((unsigned char *)apAligned[iIndex])[0] = (unsigned char)iIndex;
        free(apAligned[iIndex]);
        apAligned[iIndex] = NULL;
    }

    printf("OVERFLOW_ALIGNED failures=%d\n", iFailures);
    fflush(stdout);
    return (0 == iFailures) ? 0 : 1;
}
