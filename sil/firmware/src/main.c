#include <stdint.h>

#include "board.h"
#include "regs.h"

volatile uint32_t g_tick_ms;
volatile uint32_t g_can_rx_count;
volatile uint32_t g_can_tx_count;

static volatile int16_t g_fb_angle[4];
static volatile int16_t g_fb_rpm[4];
static volatile int16_t g_fb_current[4];
static volatile uint8_t g_fb_temp[4];

void SysTick_Handler(void)
{
    g_tick_ms++;
}

void uart_putc(char c)
{
    while ((USART2->SR & USART_SR_TXE) == 0) {
    }
    USART2->DR = (uint32_t)(uint8_t)c;
}

void uart_puts(const char *s)
{
    while (*s != '\0') {
        uart_putc(*s++);
    }
}

void uart_put_u32(uint32_t value)
{
    char buf[10];
    uint32_t i = 0;

    if (value == 0) {
        uart_putc('0');
        return;
    }
    while (value > 0 && i < sizeof(buf)) {
        buf[i++] = (char)('0' + (value % 10u));
        value /= 10u;
    }
    while (i > 0) {
        uart_putc(buf[--i]);
    }
}

void uart_put_i32(int32_t value)
{
    if (value < 0) {
        uart_putc('-');
        uart_put_u32((uint32_t)(-value));
    } else {
        uart_put_u32((uint32_t)value);
    }
}

void led_set(uint32_t mask)
{
    GPIOD->BSRR = (mask & 0xFu) << 12;
}

void led_clear(uint32_t mask)
{
    GPIOD->BSRR = (mask & 0xFu) << (12 + 16);
}

void can_init(void)
{
    /* Exit sleep, then enter initialization mode. */
    CAN1->MCR &= ~CAN_MCR_SLEEP;
    while ((CAN1->MSR & CAN_MSR_SLAK) != 0) {
    }

    CAN1->MCR |= CAN_MCR_INRQ;
    while ((CAN1->MSR & CAN_MSR_INAK) == 0) {
    }

    /* 1 Mbit/s from a 16 MHz APB1 clock: BRP=1, TS1=13, TS2=2, SJW=1. */
    CAN1->BTR = 0x001C0000u;
    CAN1->MCR |= CAN_MCR_ABOM;

    /* Filter bank 0: 16-bit mask mode, accept everything into FIFO0. */
    CAN1->FMR |= CAN_FMR_FINIT;
    CAN1->FS1R = 0;
    CAN1->FM1R = 0;
    CAN1->FFA1R = 0;
    CAN1->FA1R = 1;
    CAN1->sFilterRegister[0].FR1 = 0;
    CAN1->sFilterRegister[0].FR2 = 0;
    CAN1->FMR &= ~CAN_FMR_FINIT;

    CAN1->MCR &= ~CAN_MCR_INRQ;
    while ((CAN1->MSR & CAN_MSR_INAK) != 0) {
    }
}

int can_send(uint16_t id, const uint8_t *data, uint8_t dlc)
{
    uint32_t tsr = CAN1->TSR;
    int mb;
    uint32_t tdlr;
    uint32_t tdhr;

    if ((tsr & CAN_TSR_TME0) != 0) {
        mb = 0;
    } else if ((tsr & CAN_TSR_TME1) != 0) {
        mb = 1;
    } else if ((tsr & CAN_TSR_TME2) != 0) {
        mb = 2;
    } else {
        return -1;
    }

    tdlr = (uint32_t)data[0]
         | ((uint32_t)data[1] << 8)
         | ((uint32_t)data[2] << 16)
         | ((uint32_t)data[3] << 24);
    tdhr = (uint32_t)data[4]
         | ((uint32_t)data[5] << 8)
         | ((uint32_t)data[6] << 16)
         | ((uint32_t)data[7] << 24);

    CAN1->sTxMailBox[mb].TIR = ((uint32_t)id << 21);
    CAN1->sTxMailBox[mb].TDTR = (uint32_t)(dlc & 0xFu);
    CAN1->sTxMailBox[mb].TDLR = tdlr;
    CAN1->sTxMailBox[mb].TDHR = tdhr;
    CAN1->sTxMailBox[mb].TIR = ((uint32_t)id << 21) | 1u;
    return 0;
}

void can_poll(void)
{
    while ((CAN1->RF0R & CAN_RF0R_FMP0_MASK) != 0) {
        uint32_t rir = CAN1->sRxMailBox[0].RIR;
        uint32_t rdlr = CAN1->sRxMailBox[0].RDLR;
        uint32_t rdhr = CAN1->sRxMailBox[0].RDHR;
        uint16_t id = (uint16_t)((rir >> 21) & 0x7FFu);

        g_can_rx_count++;

        if (id >= 0x201u && id <= 0x204u) {
            uint32_t idx = (uint32_t)(id - 0x201u);
            uint16_t angle = (uint16_t)(((rdlr & 0xFFu) << 8) | ((rdlr >> 8) & 0xFFu));
            int16_t rpm = (int16_t)(uint16_t)(((rdlr >> 16) & 0xFFu) << 8) | (uint16_t)((rdlr >> 24) & 0xFFu);
            int16_t current = (int16_t)(uint16_t)(((rdhr & 0xFFu) << 8) | ((rdhr >> 8) & 0xFFu));

            g_fb_angle[idx] = (int16_t)angle;
            g_fb_rpm[idx] = rpm;
            g_fb_current[idx] = current;
            g_fb_temp[idx] = (uint8_t)((rdhr >> 16) & 0xFFu);
        }

        CAN1->RF0R = CAN_RF0R_RFOM0;
    }
}

void board_init(void)
{
    RCC->AHB1ENR |= RCC_AHB1ENR_GPIOAEN | RCC_AHB1ENR_GPIODEN;
    RCC->APB1ENR |= RCC_APB1ENR_USART2EN | RCC_APB1ENR_CAN1EN;

    /* PA2/PA3: USART2 TX/RX, AF7. */
    GPIOA->MODER = (GPIOA->MODER & ~(0xFu << 4)) | (0xAu << 4);
    GPIOA->AFR[0] = (GPIOA->AFR[0] & ~(0xFFu << 8)) | (0x77u << 8);

    /* PA11/PA12: CAN1 RX/TX, AF9. */
    GPIOA->MODER = (GPIOA->MODER & ~(0xFu << 22)) | (0xAu << 22);
    GPIOA->AFR[1] = (GPIOA->AFR[1] & ~(0xFFu << 12)) | (0x99u << 12);

    /* PD12..PD15: status LEDs. */
    GPIOD->MODER = (GPIOD->MODER & ~(0xFFu << 24)) | (0x55u << 24);
    led_clear(0xF);

    USART2->BRR = 139;
    USART2->CR1 = USART_CR1_UE | USART_CR1_TE | USART_CR1_RE;

    can_init();

    SYSTICK->LOAD = (BOARD_CPU_HZ / BOARD_SYSTICK_HZ) - 1u;
    SYSTICK->VAL = 0;
    SYSTICK->CTRL = 7u;
}

int main(void)
{
    uint32_t last_tick = 0;
    uint32_t last_print = 0;
    int32_t command = 0;
    int32_t direction = 1;

    board_init();
    uart_puts("sil stm32f4 can demo\n");

    for (;;) {
        uint32_t now;

        can_poll();
        now = g_tick_ms;
        if (now == last_tick) {
            continue;
        }
        last_tick = now;

        /*
         * A triangle-wave current command for four C620 ESCs.  It exists only
         * to make the bus observable; replace this block with the real control
         * law when the firmware is swapped in.
         */
        command += direction * 8;
        if (command >= 12000) {
            command = 12000;
            direction = -1;
        } else if (command <= -12000) {
            command = -12000;
            direction = 1;
        }

        {
            uint8_t frame[8];
            int32_t currents[4] = {command, command, command, command};
            uint32_t i;

            for (i = 0; i < 4; i++) {
                int32_t value = currents[i];
                frame[i * 2] = (uint8_t)((value >> 8) & 0xFF);
                frame[i * 2 + 1] = (uint8_t)(value & 0xFF);
            }
            if (can_send(0x200u, frame, 8) == 0) {
                g_can_tx_count++;
            }
        }

        if (now - last_print >= 500u) {
            last_print = now;
            uart_puts("t=");
            uart_put_u32(now);
            uart_puts(" cmd=");
            uart_put_i32(command);
            uart_puts(" tx=");
            uart_put_u32(g_can_tx_count);
            uart_puts(" rx=");
            uart_put_u32(g_can_rx_count);
            uart_puts(" rpm=");
            uart_put_i32(g_fb_rpm[0]);
            uart_putc(',');
            uart_put_i32(g_fb_rpm[1]);
            uart_putc(',');
            uart_put_i32(g_fb_rpm[2]);
            uart_putc(',');
            uart_put_i32(g_fb_rpm[3]);
            uart_putc('\n');
            led_set(0xF);
            led_clear(0xF);
        }
    }
}
