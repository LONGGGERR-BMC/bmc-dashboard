//lijielong_BMC_20261224 +, release a large owner while its diagnostic resolves symbols.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <stdlib.h>
#include <unistd.h>

#define OWNER_SIZE (8U * 1024U * 1024U)
static pthread_barrier_t g_tBarrier;
static _Thread_local int g_iPause;

static void *release_owner(void *pOwner)
{
    if (NULL != pOwner)
    {
        pthread_barrier_wait(&g_tBarrier);
        free(pOwner);
        pthread_barrier_wait(&g_tBarrier);
    }
    return NULL;
}

/* Intercept only the diagnostic thread's symbol lookup. */
int dladdr(const void *pAddress, Dl_info *ptInfo)
{
    (void)pAddress;
    (void)ptInfo;
    if (0 != g_iPause)
    {
        g_iPause = 0;
        pthread_barrier_wait(&g_tBarrier);
        pthread_barrier_wait(&g_tBarrier);
    }
    return 0;
}

int main(void)
{
    pthread_t tThread;
    char *pcOwner = malloc(OWNER_SIZE);
    void (*volatile pfnFree)(void *) = free;
    alarm(10);
    if ((NULL == pcOwner) || (0 != pthread_barrier_init(&g_tBarrier, NULL, 2)) ||
        (0 != pthread_create(&tThread, NULL, release_owner, pcOwner)))
    {
        return 2;
    }
    g_iPause = 1;
    pfnFree(pcOwner + 16);
    if (0 != g_iPause)
    {
        return 3;
    }
    pthread_join(tThread, NULL);
    pthread_barrier_destroy(&g_tBarrier);
    return 0;
}
