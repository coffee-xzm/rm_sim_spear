CROSS   ?= arm-none-eabi-
CC      := $(CROSS)gcc
OBJCOPY := $(CROSS)objcopy
SIZE    := $(CROSS)size

BUILD   := build
TARGET  := $(BUILD)/sil.elf
SOURCES := src/startup.c src/main.c
OBJECTS := $(patsubst src/%.c,$(BUILD)/%.o,$(SOURCES))

CFLAGS  := -mcpu=cortex-m4 -mthumb -mfloat-abi=soft -std=c11 -O2 -g \
           -Wall -Wextra -Werror -ffreestanding -fno-common \
           -ffp-contract=off -Isrc
LDFLAGS := -T linker.ld -nostdlib -Wl,--gc-sections -Wl,-Map=$(BUILD)/sil.map

.PHONY: all clean

all: $(TARGET) $(BUILD)/sil.bin

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/%.o: src/%.c | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(TARGET): $(OBJECTS) linker.ld | $(BUILD)
	$(CC) $(CFLAGS) $(OBJECTS) $(LDFLAGS) -o $@
	$(SIZE) $@

$(BUILD)/sil.bin: $(TARGET)
	$(OBJCOPY) -O binary $< $@

clean:
	rm -rf $(BUILD)
