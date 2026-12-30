//lijielong_BMC_20261224 +, exercise allocations and signal ownership before constructors.
#include <malloc.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void *g_pEarly;
static void *g_pResize;
static volatile sig_atomic_t g_iReceived;

static void receive_signal(int iSignal, siginfo_t *ptInfo, void *pContext)
{
    if ((SIGUSR1 == iSignal) && (NULL != ptInfo) && (NULL != pContext))
    {
        g_iReceived = 1;
    }
}

static void prepare(void)
{
    struct sigaction tAction;
    memset(&tAction, 0, sizeof(tAction));
    sigemptyset(&tAction.sa_mask);
    tAction.sa_flags = SA_SIGINFO;
    tAction.sa_sigaction = receive_signal;
    if (0 != sigaction(SIGUSR1, &tAction, NULL))
    {
        _exit(2);
    }
    g_pEarly = malloc(64);
    g_pResize = calloc(1, 64);
}

__attribute__((section(".preinit_array"), used))
static void (*g_pfnPrepare)(void) = prepare;

int main(void)
{
    struct sigaction tAction;
    void *pData = NULL;
    int iResult = 0;
    memset(&tAction, 0, sizeof(tAction));
    if (NULL == g_pEarly)
    {
        return 2;
    }
    free(g_pEarly);
    if (NULL == g_pResize)
    {
        return 2;
    }
    pData = realloc(g_pResize, 128);
    if ((NULL == pData) || (0 != *(unsigned char *)pData))
    {
        return 3;
    }
    free(pData);
    if ((0 != sigaction(SIGUSR1, NULL, &tAction)) ||
        (0 == (tAction.sa_flags & SA_SIGINFO)) ||
        (receive_signal != tAction.sa_sigaction))
    {
        iResult |= 4;
    }
    else
    {
        raise(SIGUSR1);
        if (0 == g_iReceived)
        {
            iResult |= 4;
        }
    }
    pData = malloc(37);
    if ((NULL == pData) || (37 > malloc_usable_size(pData)))
    {
        iResult |= 8;
    }
    free(pData);
    return iResult;
}
