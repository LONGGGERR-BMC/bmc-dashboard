#include <pthread.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define THREAD_COUNT 32
#define LOOP_COUNT 2000

static void *first_touch_worker(void *pArg)
{
    unsigned int uiRound = (unsigned int)(uintptr_t)pArg;
    unsigned int uiIndex = 0;
    int iFailures = 0;

    for (uiIndex = 0; uiIndex < LOOP_COUNT; uiIndex++)
    {
        size_t uiSize = 16 + ((uiIndex + uiRound) % 128);
        void *pPtr = malloc(uiSize);
        if (pPtr == NULL)
        {
            iFailures++;
        }
        else
        {
            memset(pPtr, (int)uiIndex, uiSize);
        }
        free(pPtr);
    }
    return (void *)(uintptr_t)iFailures;
}

int main(void)
{
    pthread_t atThreads[THREAD_COUNT];
    unsigned int uiIndex = 0;
    unsigned int uiFailures = 0;

    for (uiIndex = 0; uiIndex < THREAD_COUNT; uiIndex++)
    {
        if (0 != pthread_create(&atThreads[uiIndex], NULL, first_touch_worker,
                                (void *)(uintptr_t)(uiIndex + 1)))
        {
            return 2;
        }
    }

    for (uiIndex = 0; uiIndex < THREAD_COUNT; uiIndex++)
    {
        void *pRet = NULL;
        pthread_join(atThreads[uiIndex], &pRet);
        uiFailures += (unsigned int)(uintptr_t)pRet;
    }

    printf("CONCURRENT_ALIVE failures=%u\n", uiFailures);
    return (0 == uiFailures) ? 0 : 1;
}
