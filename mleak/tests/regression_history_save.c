//lijielong_BMC_20261224 +, a failed buffered write must preserve the last snapshot.
#include "../mleak_web.c"
#include <signal.h>
#include <sys/resource.h>

int main(void)
{
    struct rlimit tLimit;
    FILE *pFile = NULL;
    int iFirst = 0;
    int iIndex = 0;
    memset(&tLimit, 0, sizeof(tLimit));
    snprintf(g_acHistoryPath, sizeof(g_acHistoryPath), "full.json");
    for (iIndex = 0; MLEAK_WEB_HIST_MAX > iIndex; iIndex++)
    {
        g_alHistTime[iIndex] = time(NULL);
    }
    g_iHistLen = MLEAK_WEB_HIST_MAX;
    mleak_web_history_push_long_locked(time(NULL), 901, 123);
    mleak_web_history_save();
    if ((0 != mleak_web_history_load()) || (1 != g_iHistLongLen) ||
        (901 != g_alHistLongLeak[0]) || (0 != g_iPendingValid) ||
        (0 != g_uiSessionCount))
    {
        return 5;
    }
    g_iHistLongHead = 0;
    g_iHistLongLen = 0;
    for (iIndex = 0; MLEAK_WEB_LONG_HIST_MAX >= iIndex; iIndex++)
    {
        mleak_web_history_push_long_locked(iIndex, iIndex, 0);
    }
    for (iIndex = 0; MLEAK_WEB_LONG_HIST_MAX > iIndex; iIndex++)
    {
        if (g_alHistLongLeak[mleak_web_history_long_index(iIndex)] != iIndex + 1)
        {
            return 6;
        }
    }
    snprintf(g_acHistoryPath, sizeof(g_acHistoryPath), "history.json");
    pFile = fopen(g_acHistoryPath, "wx");
    if (NULL == pFile)
    {
        return 2;
    }
    fputs("original", pFile);
    fclose(pFile);
    signal(SIGXFSZ, SIG_IGN);
    tLimit.rlim_cur = 1;
    tLimit.rlim_max = 1;
    if (0 != setrlimit(RLIMIT_FSIZE, &tLimit))
    {
        return 3;
    }
    mleak_web_history_save();
    pFile = fopen(g_acHistoryPath, "r");
    if (NULL == pFile)
    {
        return 4;
    }
    iFirst = fgetc(pFile);
    fclose(pFile);
    return ('o' != iFirst);
}
