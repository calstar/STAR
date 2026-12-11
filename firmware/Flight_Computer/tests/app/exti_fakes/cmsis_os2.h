/* The two CMSIS-RTOS2 names board_exti.c uses; test_board_exti.c records
 * every osThreadFlagsSet. */
#ifndef TEST_EXTI_CMSIS_OS2_H
#define TEST_EXTI_CMSIS_OS2_H
#include <stdint.h>
typedef void* osThreadId_t;
uint32_t osThreadFlagsSet(osThreadId_t thread, uint32_t flags);
#endif
