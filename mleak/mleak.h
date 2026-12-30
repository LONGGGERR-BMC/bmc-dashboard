/*
 * mleak.h - public interface of the heap leak tracking library.
 *
 * The library interposes the C heap APIs and keeps every tracked block in an
 * internal list. The report prints the still allocated blocks together with
 * the function that requested the memory, so a leak can be located by address.
 *
 * Usage:
 *   LD_PRELOAD=./libmleak.so ./your_app           preload, no code change
 *   gcc app.c libmleak.a -ldl -lpthread -rdynamic  link in, libc symbols replaced
 */
//lijielong_BMC_20261209 +, add malloc leak tracking library.

#ifndef MLEAK_H
#define MLEAK_H

#ifdef __cplusplus
extern "C" {
#endif

/******************************************************************************
 * Function    : mleak_report_live
 * Description : Print all blocks that are still allocated. Each entry shows the
 *               user address, the requested size and the allocation site, so
 *               the caller of the leaking function can be identified.
 * Parameters  : None
 * Return      : None
 * Notes       : Safe to call at any time. The report is written to stderr or
 *               to the file given by the MLEAK_LOG environment variable.
 ******************************************************************************/
void mleak_report_live(void);

/******************************************************************************
 * Function    : mleak_report_stats
 * Description : Print the number of tracked live blocks, the tracked bytes and
 *               the number of allocations that could not be tracked.
 * Parameters  : None
 * Return      : None
 * Notes       : Cheap enough to be called from a debug command handler.
 ******************************************************************************/
void mleak_report_stats(void);

#ifdef __cplusplus
}
#endif

#endif /* MLEAK_H */
