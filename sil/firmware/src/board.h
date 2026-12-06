#ifndef SIL_BOARD_H
#define SIL_BOARD_H

#include <stdint.h>

#define BOARD_CPU_HZ       16000000u
#define BOARD_SYSTICK_HZ   1000u
#define BOARD_UART_BAUD    115200u

extern volatile uint32_t g_tick_ms;
extern volatile uint32_t g_can_rx_count;
extern volatile uint32_t g_can_tx_count;

void board_init(void);

void uart_putc(char c);
void uart_puts(const char *s);
void uart_put_u32(uint32_t value);
void uart_put_i32(int32_t value);

void can_init(void);
int can_send(uint16_t id, const uint8_t *data, uint8_t dlc);
void can_poll(void);

void led_set(uint32_t mask);
void led_clear(uint32_t mask);

#endif
