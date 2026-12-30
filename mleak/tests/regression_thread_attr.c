#define _GNU_SOURCE
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static volatile int g_iWorkerReady = 0;
static volatile int g_iStop = 0;
static void *g_pWorkerBlock = NULL;
static void *g_pKeepBlock = NULL;

static void *worker(void *pArg)
{
    void *pBlock = NULL;

    (void)pArg;
    (void)pthread_setname_np(pthread_self(), "attr_worker");

    pBlock = malloc(2222);
    if (NULL == pBlock)
    {
        return NULL;
    }
    memset(pBlock, 0x5a, 2222);
    g_pWorkerBlock = pBlock;

    g_pKeepBlock = malloc(3333);
    if (NULL != g_pKeepBlock)
    {
        memset(g_pKeepBlock, 0x33, 3333);
    }

    g_iWorkerReady = 1;
    while (0 == g_iStop)
    {
        usleep(1000);
    }
    return NULL;
}

int main(void)
{
    pthread_t tWorker;
    void *pNewBlock = NULL;

    (void)pthread_setname_np(pthread_self(), "attr_main");

    if (0 != pthread_create(&tWorker, NULL, worker, NULL))
    {
        fprintf(stderr, "cannot create worker thread\n");
        return 1;
    }

    while (0 == g_iWorkerReady)
    {
        usleep(1000);
    }

    if (NULL == g_pWorkerBlock)
    {
        fprintf(stderr, "worker allocation missing\n");
        return 1;
    }

    pNewBlock = realloc(g_pWorkerBlock, 2223);
    if (NULL == pNewBlock)
    {
        fprintf(stderr, "main-thread realloc failed\n");
        return 1;
    }
    memset(pNewBlock, 0xa5, 2223);
    g_pWorkerBlock = pNewBlock;

    printf("THREAD_ATTR_READY tid=%ld\n", (long)getpid());
    fflush(stdout);

    while (0 == g_iStop)
    {
        sleep(1);
    }

    pthread_join(tWorker, NULL);
    return 0;
}
