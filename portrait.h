#pragma once

#include <algorithm>
#include "driver/gpio.h"
#include "driver/pulse_cnt.h"
#include "driver/spi_master.h"
#include "driver/rtc_io.h"
#include "esphome/components/deep_sleep/deep_sleep_component.h"
#include "esp_partition.h"
#include "esp_sntp.h"
#include "esphome/components/http_request/http_request.h"
#include "esphome/components/wifi/wifi_component.h"
#include "esphome/core/application.h"
#include <atomic>
#include "esp_event.h"
#include "esp_wifi.h"
#include "esp_timer.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace photo_frame {

class Panel {
  static constexpr auto MASTER = GPIO_NUM_18, SLAVE = GPIO_NUM_22, DC = GPIO_NUM_27;
  static constexpr auto RESET = GPIO_NUM_26, BUSY = GPIO_NUM_25, POWER = GPIO_NUM_33;
  static constexpr int HALF = 1600 * 300;
  static constexpr int SIZE = HALF * 2;
  static constexpr const char *TAG = "portrait";

  const esp_partition_t *flash_{};
  alignas(4) uint8_t buf_[4096];
  uint32_t minutes_{15};
  uint32_t check_ms_{};
  bool idle_{};
  char reset_busy_[6]{};
  const char *stage_{"Reset"};
  uint32_t pon_ms_{}, refresh_ms_{};
  static constexpr auto TOUCH = GPIO_NUM_32;
  char last_[12]{};

  static constexpr auto CLK = GPIO_NUM_13, DIN = GPIO_NUM_14;
  std::atomic<bool> running_{false};
  std::atomic<bool> wifi_stopped_{false};
  bool pins_ok_{}, probe_{};
  std::string result_;

  static void ms(uint32_t duration) { vTaskDelay(pdMS_TO_TICKS(duration) + 1); }

  static void select(bool master, bool slave) {
    gpio_set_level(MASTER, !master);
    gpio_set_level(SLAVE, !slave);
  }

  static void off() {
    gpio_set_level(RESET, 0);
    gpio_set_level(DC, 0);
    select(true, true);
    gpio_set_level(CLK, 0);
    gpio_set_level(DIN, 0);
    // Waveshare external GPIO shutdown requires more than 50 ms before VDD falls.
    ms(70);
    gpio_set_level(POWER, 0);
  }

  static bool init_pins() {
    gpio_config_t outputs{};
    outputs.mode = GPIO_MODE_OUTPUT;
    for (auto pin : {RESET, DC, MASTER, SLAVE, CLK, DIN, POWER}) {
      gpio_set_level(pin, 0);
      outputs.pin_bit_mask |= 1ULL << pin;
    }
    gpio_config_t input{};
    input.pin_bit_mask = 1ULL << BUSY;
    input.mode = GPIO_MODE_INPUT;
    return gpio_config(&outputs) == ESP_OK && gpio_input_enable(POWER) == ESP_OK &&
           gpio_config(&input) == ESP_OK;
  }

  static int64_t wait_busy(int level, uint32_t limit_ms) {
    const auto start = esp_timer_get_time();
    // D25 briefly goes HIGH for ~0.26 us after reset even on a failed start.
    bool matched = false;
    while (esp_timer_get_time() - start < int64_t(limit_ms) * 1000) {
      const bool current = gpio_get_level(BUSY) == level;
      if (current && matched) return esp_timer_get_time() - start;
      matched = current;
      ms(1);
    }
    return -1;
  }

  // Leave RST low so the diagnostic can read the counter before releasing reset.
  static void reset_pulses(bool pi_cycle, char *trace = nullptr) {
    gpio_set_level(RESET, 0);
    gpio_set_level(POWER, 1);
    if (pi_cycle) {
      ms(30);
      gpio_set_level(POWER, 0);
      ms(30);
      gpio_set_level(POWER, 1);
      ms(30);
    } else {
      ms(100);
    }
    select(false, false);
    for (int level : {1, 0, 1, 0}) {
      gpio_set_level(RESET, level);
      ms(30);
      if (trace) *trace++ = gpio_get_level(BUSY) ? '1' : '0';
    }
  }

  static int pulls() {
    gpio_set_pull_mode(BUSY, GPIO_PULLUP_ONLY);
    ms(5);
    int up = gpio_get_level(BUSY);
    gpio_set_pull_mode(BUSY, GPIO_PULLDOWN_ONLY);
    ms(5);
    int down = gpio_get_level(BUSY);
    gpio_set_pull_mode(BUSY, GPIO_FLOATING);
    return 10 * up + down;
  }

  bool measure_busy(pcnt_unit_handle_t counter) {
    bool any_release = false;
    for (int seconds : {1, 10, 60, 0}) {
      const bool pi = seconds == 0;
      if (pi && any_release) break;
      off();
      ms(pi ? 1000 : seconds * 1000);
      const int unpowered = pulls();
      int held = -1;
      if (!pi) {
        gpio_set_level(POWER, 1);
        ms(100);
        held = pulls();
      }
      if (pcnt_unit_clear_count(counter) != ESP_OK) return false;
      reset_pulses(pi);
      const int power = gpio_get_level(POWER);
      int control, early, total;
      if (pcnt_unit_get_count(counter, &control) != ESP_OK) return false;
      gpio_set_level(RESET, 1);
      esp_rom_delay_us(200);
      const int immediate = gpio_get_level(BUSY);
      if (pcnt_unit_get_count(counter, &early) != ESP_OK) return false;
      const auto elapsed = wait_busy(1, 10000);
      if (elapsed >= 0 && elapsed < 10000000) ms((10000000 - elapsed) / 1000);
      if (pcnt_unit_get_count(counter, &total) != ESP_OK) return false;
      const int released = pulls();
      any_release |= elapsed >= 0 && released == 11;
      char line[100];
      snprintf(line, sizeof(line), "%s%d off=%02d rst=%02d pwr=%d 200us=%d wait=%lld end=%02d rise=%d/%d/%d",
               pi ? "Pi" : "s", seconds, unpowered, held, power, immediate, (long long)elapsed, released,
               control, early - control, total - early);
      ESP_LOGI(TAG, "%s", line);
      if (!result_.empty()) result_ += " | ";
      result_ += line;
    }
    if (result_.size() > 255) result_ = "Viele Flanken, siehe ESPHome-Log";
    return true;
  }

  void epd_probe() {
    pcnt_unit_config_t cfg{};
    cfg.low_limit = -1;
    cfg.high_limit = 30000;
    cfg.flags.accum_count = 1;
    pcnt_chan_config_t input{};
    input.edge_gpio_num = BUSY;
    input.level_gpio_num = -1;
    pcnt_unit_handle_t counter{};
    pcnt_channel_handle_t chan{};
    bool enabled = pcnt_new_unit(&cfg, &counter) == ESP_OK &&
                   pcnt_new_channel(counter, &input, &chan) == ESP_OK &&
                   pcnt_channel_set_edge_action(chan, PCNT_CHANNEL_EDGE_ACTION_INCREASE,
                                               PCNT_CHANNEL_EDGE_ACTION_HOLD) == ESP_OK &&
                   pcnt_unit_set_glitch_filter(counter, nullptr) == ESP_OK &&
                   pcnt_unit_add_watch_point(counter, cfg.high_limit) == ESP_OK &&
                   pcnt_unit_enable(counter) == ESP_OK;
    bool started = enabled && pcnt_unit_start(counter) == ESP_OK;
    if (!started || !measure_busy(counter)) result_ = "Fehler beim BUSY-Flankenzähler";
    if (started) pcnt_unit_stop(counter);
    if (enabled) pcnt_unit_disable(counter);
    if (chan) pcnt_del_channel(chan);
    if (counter) pcnt_del_unit(counter);
  }

  spi_device_handle_t spi_{};

  bool tx(const void *p, size_t count) {
    spi_transaction_t t{};
    t.length = count * 8;
    t.tx_buffer = p;
    return spi_device_polling_transmit(spi_, &t) == ESP_OK;
  }

  bool command(uint8_t cmd, std::initializer_list<uint8_t> data = {}, bool both = true) {
    // Waveshare HAT+ (E) uses the first byte after CS falls as the command.
    uint8_t bytes[10] = {cmd};
    if (data.size() >= sizeof(bytes)) return false;
    std::copy(data.begin(), data.end(), bytes + 1);
    select(true, both);
    bool ok = tx(bytes, 1 + data.size());
    select(false, false);
    return ok;
  }

  bool send_half(int side) {
    const uint8_t dtm = 0x10;
    select(side == 0, side == 1);
    bool ok = tx(&dtm, 1);
    for (int row = 0; ok && row < 1600; ++row) {
      ok = esp_partition_read(flash_, side * HALF + row * 300, buf_, 300) == ESP_OK && tx(buf_, 300);
      if (row % 32 == 31) ms(1);
    }
    select(false, false);
    return ok;
  }

  bool refresh() {
    stage_ = "SPI-Init";
    spi_device_interface_config_t dev{};
    dev.mode = 0;
    dev.clock_speed_hz = 2000000;
    dev.spics_io_num = -1;
    dev.queue_size = 1;
    if (spi_bus_add_device(SPI2_HOST, &dev, &spi_) != ESP_OK) return false;
    stage_ = "BUSY vor SPI";
    if (!gpio_get_level(BUSY)) return false;
    stage_ = "Register";
    if (!command(0x74, {0xc0,0x1c,0x1c,0xcc,0xcc,0xcc,0x15,0x15,0x55}, false)) return false;
    if (!command(0xf0, {0x49,0x55,0x13,0x5d,0x05,0x10})) return false;
    if (!command(0x00, {0xdf,0x69})) return false;
    if (!command(0x50, {0xf7})) return false;
    if (!command(0x60, {0x03,0x03})) return false;
    if (!command(0x86, {0x10})) return false;
    if (!command(0xe3, {0x22})) return false;
    if (!command(0xe0, {0x01})) return false;
    if (!command(0x61, {0x04,0xb0,0x03,0x20})) return false;
    if (!command(0x01, {0x0f,0x00,0x28,0x2c,0x28,0x38}, false)) return false;
    if (!command(0xb6, {0x07}, false)) return false;
    if (!command(0x06, {0xe8,0x28}, false)) return false;
    if (!command(0xb7, {0x01}, false)) return false;
    if (!command(0x05, {0xe8,0x28}, false)) return false;
    if (!command(0xb0, {0x01}, false)) return false;
    if (!command(0xb1, {0x02}, false)) return false;
    stage_ = "Bildhälfte M";
    if (!send_half(0)) return false;
    stage_ = "Bildhälfte S";
    if (!send_half(1)) return false;

    stage_ = "PON-Start";
    const auto pon = esp_timer_get_time();
    if (!command(0x04) || wait_busy(0, 1000) < 0) return false;
    stage_ = "Einschalten";
    ms(80);
    const bool powered = wait_busy(1, 5000) >= 0;
    pon_ms_ = (esp_timer_get_time() - pon) / 1000;
    if (!powered) return false;
    ms(50);
    stage_ = "Refresh-Start";
    const auto before = esp_timer_get_time();
    if (!command(0x12, {0x00}) || wait_busy(0, 1000) < 0) return false;
    stage_ = "Refresh-Ende";
    if (wait_busy(1, 90000) < 0) return false;
    refresh_ms_ = (esp_timer_get_time() - before) / 1000;

    stage_ = "Abschalten";
    if (!command(0x02, {0x00})) return false;
    ms(200);
    if (wait_busy(1, 5000) < 0) return false;
    ms(250);
    stage_ = "Panel-Schlaf";
    if (!command(0x07, {0xa5})) return false;
    ms(2000);
    stage_ = "Refresh zu kurz";
    return refresh_ms_ >= 5000;
  }

  bool display() {
    stage_ = "WLAN-Stopp";
    if (!wifi_stopped()) return false;
    ESP_LOGI(TAG, "WiFi STA stopped, starting display");
    off();
    ms(1000);
    reset_pulses(false, reset_busy_);
    stage_ = "PWR vor Resetfreigabe";
    if (!gpio_get_level(POWER)) return false;
    gpio_set_level(RESET, 1);
    ms(30);
    reset_busy_[4] = gpio_get_level(BUSY) ? '1' : '0';
    const bool released = wait_busy(1, 5000) >= 0;
    stage_ = "PWR niedrig";
    if (!gpio_get_level(POWER)) return false;
    stage_ = "Reset";
    if (!released) return false;

    // Leave SPI detached until the controller is ready.
    stage_ = "SPI-Bus";
    spi_bus_config_t bus{};
    bus.mosi_io_num = DIN;
    bus.sclk_io_num = CLK;
    bus.miso_io_num = bus.quadwp_io_num = bus.quadhd_io_num = -1;
    bus.max_transfer_sz = sizeof(buf_);
    bool ok = spi_bus_initialize(SPI2_HOST, &bus, SPI_DMA_CH_AUTO) == ESP_OK;
    if (ok) {
      ok = refresh();
      if (ok) stage_ = "SPI-Freigabe";
      if (spi_ && spi_bus_remove_device(spi_) != ESP_OK) ok = false;
      spi_ = nullptr;
      if (spi_bus_free(SPI2_HOST) != ESP_OK) ok = false;
    }
    gpio_config_t lines{};
    lines.mode = GPIO_MODE_OUTPUT;
    lines.pin_bit_mask = (1ULL << CLK) | (1ULL << DIN);
    if (gpio_config(&lines) != ESP_OK) ok = false;
    return ok;
  }

  void show_photo() {
    ready = display();
    result_ = ready ? "OK" : std::string("Fehler bei ") + stage_;
    if (refresh_ms_) result_ += ", Refresh " + std::to_string(refresh_ms_) + " ms";
    if (pon_ms_) result_ += ", PON " + std::to_string(pon_ms_) + " ms";
    if (reset_busy_[0]) result_ += std::string(", BUSY ") + reset_busy_;
    if (reset_busy_[4]) result_ += std::string(", PWR 1") + (gpio_get_level(POWER) ? "1" : "0");
    ESP_LOGI(TAG, "%s", result_.c_str());
  }

  static void work(void *arg) {
    auto *self = static_cast<Panel *>(arg);
    if (self->probe_) self->epd_probe();
    else self->show_photo();
    off();
    self->running_.store(false);
    vTaskDelete(nullptr);
  }

 public:
  bool running() const { return running_.load(); }
  bool wifi_stopped() const { return wifi_stopped_.load(); }
  const std::string &result() const { return result_; }

  void launch(bool probe) {
    if (running_.exchange(true)) return;
    probe_ = probe;
    result_.clear();
    if (!probe) {
      if (!ready) {
        result_ = "Kein geprüftes Foto";
        running_.store(false);
        return;
      }
      ready = false;
    }
    // Allocate and free the SPI interrupt on the same core.
    if (!pins_ok_ || xTaskCreatePinnedToCore(work, "epd_panel", 6144, this, 1, nullptr, 1) != pdPASS) {
      result_ = pins_ok_ ? "Fehler beim Taskstart" : "Fehler bei GPIO-Setup";
      running_.store(false);
    }
  }

  void setup() {
    auto stopped = [](void *ctx, esp_event_base_t, int32_t, void *) {
      static_cast<Panel *>(ctx)->wifi_stopped_.store(true);
    };
    if (esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_STOP, stopped, this) != ESP_OK)
      ESP_LOGE(TAG, "Cannot observe WiFi STA stop");
    touch = esphome::deep_sleep::primary_wakeup_cause() == ESP_SLEEP_WAKEUP_EXT0;
    rtc_gpio_deinit(TOUCH);
    gpio_set_direction(TOUCH, GPIO_MODE_INPUT);
    gpio_set_pull_mode(TOUCH, GPIO_PULLDOWN_ONLY);
    ESP_LOGI(TAG, "Touch wake=%d, D32=%d", touch, gpio_get_level(TOUCH));
    pins_ok_ = init_pins();
    gpio_hold_dis(POWER);
    gpio_deep_sleep_hold_dis();
    flash_ = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_ANY, "frame");
  }

  bool ready{}, maintenance{}, touch{};
  uint32_t request_time{}, image_crc{};

  void begin_check() {
    check_ms_ = esphome::millis();
    ready = maintenance = idle_ = false;
    wifi_stopped_.store(false);
    result_ = "Fehler beim Bildabruf";
    minutes_ = 15;
    stage_ = "Reset";
    pon_ms_ = refresh_ms_ = 0;
    memset(reset_busy_, 0, sizeof(reset_busy_));
  }

  bool check_due() const {
    return esphome::millis() - check_ms_ >= minutes_ * 60000u;
  }

  bool failed() const { return !ready && !idle_ && !maintenance; }

  const char *last_header(uint32_t displayed, uint32_t fetched, bool manual) {
    request_time = ::time(nullptr);
    // A failed reset must not turn every maintenance poll into a flash rewrite.
    const uint32_t anchor = manual ? displayed : std::max(displayed, fetched);
    snprintf(last_, sizeof(last_), "%u", unsigned(anchor));
    ESP_LOGI(TAG, "Frame interval anchor %u", unsigned(anchor));
    return last_;
  }

  void download(esphome::http_request::HttpContainer *response) {
    auto *wifi = esphome::wifi::global_wifi_component;
    ESP_LOGI(TAG, "HTTP %d, %u bytes, RSSI %d dBm, channel %d", response->status_code,
             unsigned(response->content_length), int(wifi->wifi_rssi()), int(wifi->get_wifi_channel()));
    auto interval = esphome::parse_number<uint32_t>(response->get_response_header("x-sleep-minutes"));
    if (response->status_code == 204 && interval && *interval >= 1 && *interval <= 43200) {
      idle_ = true;
      minutes_ = *interval;
      ESP_LOGI(TAG, "Check OK, no image transfer or refresh");
      return;
    }
    if (response->status_code == 204 && !interval) {
      ESP_LOGI(TAG, "OTA maintenance window: 10 minutes");
      maintenance = true;
      minutes_ = 15;
      return;
    }
    auto fail = [&](const char *why) {
      result_ = std::string("Fehler beim Bildabruf, ") + why + ", " +
                std::to_string(response->get_bytes_read()) + " Bytes";
      ESP_LOGW(TAG, "%s", result_.c_str());
    };
    if (response->status_code != 200 || response->content_length != SIZE) return fail("HTTP oder Bildgröße");
    if (!flash_ || flash_->size < SIZE) return fail("Bildpartition");
    auto expected = esphome::parse_number<uint32_t>(response->get_response_header("x-frame-crc32"));
    if (!interval || *interval < 5 || *interval > 43200 || !expected) return fail("HTTP-Header");
    auto before = esphome::millis();
    for (int pos = 0; pos < SIZE; pos += sizeof(buf_)) {
      size_t n = std::min<size_t>(sizeof(buf_), SIZE - pos);
      if (esphome::millis() - before >= 120000) return fail("Zeitlimit");
      const auto read = esphome::http_request::http_read_fully(response, buf_, n, n, 12000);
      if (read.status != esphome::http_request::HttpReadStatus::OK || response->get_bytes_read() != pos + n) {
        ESP_LOGW(TAG, "HTTP read status=%d error=%d", int(read.status), read.error_code);
        return fail("Übertragung abgebrochen");
      }
      if (esp_partition_erase_range(flash_, pos, sizeof(buf_)) != ESP_OK ||
          esp_partition_write(flash_, pos, buf_, n) != ESP_OK) return fail("Flash schreiben");
      if ((pos + n) % 262144 == 0)
        ESP_LOGI(TAG, "%u bytes in %u ms, RSSI %d dBm", unsigned(pos + n),
                 unsigned(esphome::millis() - before), int(wifi->wifi_rssi()));
    }
    uint32_t crc = 0;
    for (int pos = 0; pos < SIZE; pos += sizeof(buf_)) {
      size_t n = std::min<size_t>(sizeof(buf_), SIZE - pos);
      if (esp_partition_read(flash_, pos, buf_, n) != ESP_OK) return fail("Flash lesen");
      crc = esphome::crc32(crc, buf_, n);
      for (size_t i = 0; i < n; ++i) {
        auto a = buf_[i] >> 4, b = buf_[i] & 15;
        if (a > 6 || a == 4 || b > 6 || b == 4) return fail("Farbcode");
      }
    }
    if (crc != *expected) return fail("Prüfsumme");
    image_crc = crc;
    // A previous reconnect must never authorize panel power.
    wifi_stopped_.store(false);
    ready = true;
    minutes_ = *interval;
    ESP_LOGI(TAG, "Verified flash and CRC, interval %u min", unsigned(minutes_));
  }

  uint32_t sleep_ms() {
    if (failed()) ESP_LOGW(TAG, "Update failed, next attempt in %u min", unsigned(minutes_));
    // Never re-arm a held or stuck sensor, which would cause a wake loop.
    if (!gpio_get_level(TOUCH)) {
      rtc_gpio_pulldown_en(TOUCH);
      if (esp_sleep_enable_ext0_wakeup(TOUCH, 1) == ESP_OK) ESP_LOGI(TAG, "Touch wake armed on D32");
    } else {
      ESP_LOGW(TAG, "D32 active, timer only this cycle");
    }
    gpio_hold_en(POWER);
    gpio_deep_sleep_hold_en();
    uint32_t duration = minutes_ * 60000u;
    if (ready || idle_) duration -= std::min<uint32_t>(esphome::millis() - check_ms_, duration - 10000u);
    ESP_LOGI(TAG, "Sleeping for %u seconds", unsigned(duration / 1000));
    return duration;
  }
};

}  // namespace photo_frame

static photo_frame::Panel panel;
