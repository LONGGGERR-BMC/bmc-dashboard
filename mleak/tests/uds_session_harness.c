/* Offline reproduction harness for the IPMIMain UDS session failure.
 *
 * The server mimics the AMI pattern: socket/bind/listen/poll/accept, then a
 * per-session calloc'd state structure. Clients connect, open a session and
 * poll commands in a loop. The harness exits non-zero when a client session
 * fails to start or a command times out.
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define SESSION_PATH    "/tmp/mleak_uds_session_test.sock"
#define SESSION_MAGIC   0x49                /* session-started marker */
#define MSG_OPEN        1
#define MSG_CMD         2
#define MSG_OK          3
#define ITERATIONS      40

struct Msg
{
    unsigned int uiType;
    unsigned int uiSession;
    char acPad[56];
};

static int g_iServerFd = -1;

static int make_socket_nonblocking(int iFd)
{
    int iFlags = fcntl(iFd, F_GETFL, 0);
    if (iFlags < 0)
    {
        return -1;
    }
    return fcntl(iFd, F_SETFL, iFlags | O_NONBLOCK);
}

static int read_full(int iFd, struct Msg *ptMsg)
{
    struct pollfd tPoll;
    size_t uiDone = 0;
    ssize_t sRet;

    tPoll.fd = iFd;
    tPoll.events = POLLIN;
    while (uiDone < sizeof(*ptMsg))
    {
        tPoll.revents = 0;
        if (poll(&tPoll, 1, 2000) <= 0)
        {
            return -1;
        }
        sRet = recv(iFd, ((char *)ptMsg) + uiDone,
                    sizeof(*ptMsg) - uiDone, 0);
        if (sRet <= 0)
        {
            return -1;
        }
        uiDone += (size_t)sRet;
    }
    return 0;
}

static int write_full(int iFd, const struct Msg *ptMsg)
{
    size_t uiDone = 0;
    ssize_t sRet;

    while (uiDone < sizeof(*ptMsg))
    {
        sRet = send(iFd, ((const char *)ptMsg) + uiDone,
                    sizeof(*ptMsg) - uiDone, 0);
        if (sRet <= 0)
        {
            if ((sRet < 0) && (errno == EAGAIN))
            {
                continue;
            }
            return -1;
        }
        uiDone += (size_t)sRet;
    }
    return 0;
}

static void server_loop(int iSessions)
{
    struct sockaddr_un tAddress;
    struct pollfd tPoll;
    int iClientFd = -1;
    int iServed = 0;
    time_t tStart = time(NULL);

    unlink(SESSION_PATH);
    g_iServerFd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (g_iServerFd < 0)
    {
        exit(3);
    }
    memset(&tAddress, 0, sizeof(tAddress));
    tAddress.sun_family = AF_UNIX;
    snprintf(tAddress.sun_path, sizeof(tAddress.sun_path), "%s", SESSION_PATH);
    if ((0 != bind(g_iServerFd, (struct sockaddr *)&tAddress, sizeof(tAddress))) ||
        (0 != listen(g_iServerFd, 16)))
    {
        exit(3);
    }
    make_socket_nonblocking(g_iServerFd);

    while (iServed < iSessions)
    {
        /* Watchdog: never wait forever, or the harness hangs when every
           client attempt failed before the server was ready. */
        if ((time(NULL) - tStart) > 20)
        {
            fprintf(stderr, "SERVER watchdog fired, served=%d\n", iServed);
            break;
        }
        tPoll.fd = g_iServerFd;
        tPoll.events = POLLIN;
        tPoll.revents = 0;
        if (poll(&tPoll, 1, 3000) <= 0)
        {
            continue;
        }
        iClientFd = accept(g_iServerFd, NULL, NULL);
        if (iClientFd < 0)
        {
            fprintf(stderr, "SERVER accept error\n");
            continue;
        }
        fprintf(stderr, "SERVER accepted client\n");
        make_socket_nonblocking(iClientFd);
        {
            /* Per-session state, allocated like the AMI session table. */
            struct Msg tRequest;
            struct Msg tReply;
            unsigned char *pState = (unsigned char *)calloc(1, 64);

            if (pState == NULL)
            {
                close(iClientFd);
                continue;
            }
            pState[0] = SESSION_MAGIC;      /* session is started */
            memset(&tRequest, 0, sizeof(tRequest));
            if (0 != read_full(iClientFd, &tRequest))
            {
                fprintf(stderr, "SERVER read failed\n");
                free(pState);
                close(iClientFd);
                continue;
            }
            fprintf(stderr, "SERVER read type=%u served=%d\n",
                    tRequest.uiType, iServed);
            if ((MSG_OPEN == tRequest.uiType) &&
                ((unsigned char)SESSION_MAGIC == pState[0]))
            {
                tReply.uiType = MSG_OK;
                tReply.uiSession = 1;
                memset(tReply.acPad, 0, sizeof(tReply.acPad));
                if (0 != write_full(iClientFd, &tReply))
                {
                    fprintf(stderr, "SERVER reply failed\n");
                }
                iServed++;
            }
            free(pState);
        }
        close(iClientFd);
    }
    fprintf(stderr, "SERVER loop end served=%d\n", iServed);
    close(g_iServerFd);
    unlink(SESSION_PATH);
}

static int client_session(int iIndex)
{
    struct sockaddr_un tAddress;
    struct Msg tRequest;
    struct Msg tReply;
    int iFd = -1;
    int iFlags = 0;

    iFd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (iFd < 0)
    {
        return -1;
    }
    memset(&tAddress, 0, sizeof(tAddress));
    tAddress.sun_family = AF_UNIX;
    snprintf(tAddress.sun_path, sizeof(tAddress.sun_path), "%s", SESSION_PATH);

    /* AMI libipmi sets the session socket nonblocking before connect, so a
       full backlog surfaces as EAGAIN "Resource temporarily unavailable". */
    iFlags = fcntl(iFd, F_GETFL, 0);
    (void)fcntl(iFd, F_SETFL, iFlags | O_NONBLOCK);
    if (0 != connect(iFd, (struct sockaddr *)&tAddress, sizeof(tAddress)))
    {
        if (EAGAIN == errno || EWOULDBLOCK == errno)
        {
            fprintf(stderr, "CLIENT connect EAGAIN\n");
            close(iFd);
            return -2;                     /* matches the BMC symptom */
        }
        close(iFd);
        return -3;
    }
    (void)fcntl(iFd, F_SETFL, iFlags);

    memset(&tRequest, 0, sizeof(tRequest));
    tRequest.uiType = MSG_OPEN;
    tRequest.uiSession = (unsigned int)iIndex;
    if (0 != write_full(iFd, &tRequest))
    {
        close(iFd);
        return -4;
    }
    if (0 != read_full(iFd, &tReply))
    {
        close(iFd);
        return -5;
    }
    if (MSG_OK != tReply.uiType)
    {
        close(iFd);
        return -6;                          /* session unstarted */
    }
    close(iFd);
    return 0;
}

int main(void)
{
    int iFail = 0;
    int iIndex = 0;
    int ITER = ITERATIONS;
    int iRet = 0;

    if (fork() == 0)
    {
        server_loop(ITERATIONS);
        return 0;
    }

    usleep(200000);          /* let the server finish bind/listen first */
    if (getenv("HARNESS_ITER") != NULL)
    {
        ITER = atoi(getenv("HARNESS_ITER"));
    }
    fprintf(stderr, "CLIENT start iterations=%d\n", ITER);
    for (iIndex = 0; iIndex < ITER; iIndex++)
    {
        iRet = client_session(iIndex);
        if (0 != iRet)
        {
            fprintf(stderr, "CLIENT attempt %d failed rc=%d\n", iIndex, iRet);
            iFail++;
        }
        usleep(2000);
    }
    fprintf(stderr, "CLIENT done fail=%d\n", iFail);
    /* Deadline: the server child exits via its own watchdog, but do not
       hang the harness if something goes wrong. */
    {
        time_t tStart = time(NULL);
        while ((wait(NULL) < 0) && (errno == EINTR))
        {
            if ((time(NULL) - tStart) > 30)
            {
                break;
            }
        }
    }
    unlink(SESSION_PATH);

    fprintf(stderr, "sessions=%d failed=%d\n", ITERATIONS, iFail);
    return (0 == iFail) ? 0 : 1;
}
