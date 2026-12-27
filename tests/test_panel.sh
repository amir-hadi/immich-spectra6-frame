#!/bin/sh
# Exercise the panel code with a simulated clock, GPIO inputs and SPI transactions.
set -eu
cd "$(dirname "$0")/.."
dir=$(mktemp -d)
trap 'rm -f "$dir/check.cpp" "$dir/check"; rmdir "$dir"' EXIT
{
cat <<'CPP'
#include <algorithm>
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <optional>
#include <string>
#include <vector>
#define ESP_LOGI(...)
#define ESP_LOGW(...)
#define pdMS_TO_TICKS(t) (t)
enum { ESP_OK = 0, pdPASS, GPIO_MODE_INPUT, GPIO_MODE_OUTPUT, GPIO_FLOATING,
       GPIO_PULLUP_ONLY, GPIO_PULLDOWN_ONLY, SPI2_HOST, SPI_DMA_CH_AUTO };
enum { GPIO_NUM_13=13, GPIO_NUM_14=14, GPIO_NUM_18=18, GPIO_NUM_22=22,
       GPIO_NUM_25=25, GPIO_NUM_26=26, GPIO_NUM_27=27, GPIO_NUM_32=32, GPIO_NUM_33=33 };
enum Fault { OK, RESET_LOW, NO_POWER, BUS_FAIL, BUS_GLITCH, READ_FAIL, TX_FAIL, PON_LOW, PON_HIGH,
             NEVER_STARTED, STILL_REFRESHING, TOO_SHORT, POF_LOW, TASK_FAIL, PULSE, PCNT_FAIL, SPIKE,
             RADIO_ON } fault;
struct gpio_config_t { uint64_t pin_bit_mask; int mode; };
struct spi_bus_config_t { int mosi_io_num, miso_io_num, sclk_io_num, quadwp_io_num, quadhd_io_num, max_transfer_sz; };
struct spi_device_interface_config_t { int mode, clock_speed_hz, spics_io_num, queue_size; };
struct spi_transaction_t { size_t length; const void *tx_buffer; };
using spi_device_handle_t = void *;
struct esp_partition_t { size_t size=960000; };
int pin[40]{}, pull, rows, bus, transitions;
int64_t now, since;
std::vector<uint8_t> commands;
enum {PCNT_CHANNEL_EDGE_ACTION_INCREASE, PCNT_CHANNEL_EDGE_ACTION_HOLD};
using pcnt_unit_handle_t = int*;
using pcnt_channel_handle_t = int*;
struct pcnt_unit_config_t { int low_limit, high_limit; struct { int accum_count; } flags; };
struct pcnt_chan_config_t { int edge_gpio_num, level_gpio_num; };
int count, units, channels;
bool counting;
int pcnt_new_unit(pcnt_unit_config_t *c,int **u){ assert(c->flags.accum_count); *u=&count; ++units; return 0; }
int pcnt_new_channel(int*,pcnt_chan_config_t *c,int **ch){
  assert(c->edge_gpio_num == 25 && c->level_gpio_num == -1);
  if (fault == PCNT_FAIL) return 1;
  *ch=&count; ++channels; return 0;
}
int pcnt_channel_set_edge_action(int*,int rise,int fall){
  assert(rise == PCNT_CHANNEL_EDGE_ACTION_INCREASE && fall == PCNT_CHANNEL_EDGE_ACTION_HOLD); return 0;
}
int pcnt_unit_set_glitch_filter(int*,void *filter){ assert(!filter); return 0; }
int pcnt_unit_add_watch_point(int*,int limit){ assert(limit>0); return 0; }
int pcnt_unit_enable(int*){ return 0; }
int pcnt_unit_start(int*){ counting=true; return 0; }
int pcnt_unit_clear_count(int*){ count=0; return 0; }
int pcnt_unit_get_count(int*,int *n){ assert(counting); *n=count; return 0; }
void pcnt_unit_stop(int*){ counting=false; }
void pcnt_unit_disable(int*){ assert(!counting); }
void pcnt_del_channel(int*){ --channels; }
void pcnt_del_unit(int*){ --units; }
void esp_rom_delay_us(int us){ now += us; if (counting && fault == PULSE) ++count; }
void vTaskDelay(int ticks){ now += ticks * 1000; assert(now < 125000000); }
void vTaskDelete(void*){}
int64_t esp_timer_get_time(){ return now; }
int xTaskCreatePinnedToCore(void (*run)(void*),const char*,int,void *arg,int,void*,int core){
  assert(core == 1);
  if (fault == TASK_FAIL) return 0;
  run(arg);
  return pdPASS;
}
int gpio_config(gpio_config_t *c){
  assert(bool(c->pin_bit_mask & (1ULL << 25)) == (c->mode == GPIO_MODE_INPUT));
  return ESP_OK;
}
int gpio_input_enable(int p){ assert(p == 33); return ESP_OK; }
void gpio_set_pull_mode(int p,int v){ assert(p == 25); pull = v; }
void gpio_set_level(int p,int v){
  assert(p != 25 && (p != 13 || !v) && (p != 14 || !v));
  if (counting && p == 26 && pin[p] && !v && pin[33]) ++count;
  if (p == 33 && pin[p] != v) {
    ++transitions;
    if (!v) for (int i : {26,27,18,22,13,14}) assert(!pin[i]);
  }
  if ((p == 18 || p == 22) && v && !pin[p] && rows && rows < 3200 && fault == OK)
    assert(rows == 1600);
  pin[p] = v;
}
int gpio_get_level(int p){
  if (p == 33) return pin[p] && fault != NO_POWER;
  assert(p == 25);
  if (!pin[33]) return pull == GPIO_PULLUP_ONLY;
  if (!pin[26]) return 1;
  if (commands.empty()) return fault != RESET_LOW && fault != PULSE && !(bus && fault == BUS_GLITCH);
  int64_t dt = now - since;
  switch (commands.back()) {
    case 0x04: return fault == PON_HIGH || (fault != PON_LOW && dt >= 300000);
    case 0x12: return fault == NEVER_STARTED || (fault == SPIKE && dt == 6000000) ||
                       (fault != STILL_REFRESHING && dt >= (fault == TOO_SHORT ? 500000 : 18700000));
    case 0x02: return fault != POF_LOW && dt >= 250000;
    default: return 1;
  }
}
int spi_bus_initialize(int host, spi_bus_config_t *cfg, int dma){
  assert(!bus && host == SPI2_HOST && dma == SPI_DMA_CH_AUTO && gpio_get_level(25));
  assert(cfg->sclk_io_num == 13 && cfg->mosi_io_num == 14 && cfg->miso_io_num == -1);
  if (fault == BUS_FAIL) return 1;
  bus = 1;
  return ESP_OK;
}
int spi_bus_add_device(int, spi_device_interface_config_t *c, void **spi){
  assert(bus == 1 && c->mode == 0 && c->clock_speed_hz == 2000000 && c->spics_io_num == -1);
  *spi = &bus; bus = 2; return ESP_OK;
}
int spi_bus_remove_device(void*){ assert(bus == 2); bus = 1; return ESP_OK; }
int spi_bus_free(int){ assert(bus == 1); bus = 0; return ESP_OK; }
int esp_partition_read(const esp_partition_t*,int pos,void *p,int n){
  if (n != 300) { memset(p, 0x12, n); return ESP_OK; }
  assert(n == 300 && pos == rows * 300 && pos < 960000);
  memset(p, pos < 480000 ? 0x12 : 0x65, n);
  return fault == READ_FAIL && rows == 1700;
}
int spi_device_polling_transmit(void*,spi_transaction_t *t){
  assert(bus == 2 && pin[33] && pin[26] && !pin[27]);
  auto data = static_cast<const uint8_t*>(t->tx_buffer);
  int cs = !pin[18] + 2 * !pin[22];
  if (t->length == 300 * 8) {
    assert(commands.back() == 0x10 && cs == (rows < 1600 ? 1 : 2));
    for (int i = 0; i < 300; ++i) assert(data[i] == (rows < 1600 ? 0x12 : 0x65));
    ++rows;
    return fault == TX_FAIL && rows == 123;
  }
  uint8_t expected[] = {0x74,0xf0,0x00,0x50,0x60,0x86,0xe3,0xe0,0x61,0x01,0xb6,
                        0x06,0xb7,0x05,0xb0,0xb1,0x10,0x10,0x04,0x12,0x02,0x07};
  size_t i = commands.size();
  assert(i < sizeof(expected) && data[0] == expected[i]);
  assert(cs == ((i == 0 || (i >= 9 && i <= 16)) ? 1 : i == 17 ? 2 : 3));
  if (i >= 18) assert(rows == 3200);
  if (i >= 19) assert(t->length == 16 && data[1] == (i == 21 ? 0xa5 : 0));
  commands.push_back(data[0]); since = now; return ESP_OK;
}
int esp_partition_erase_range(const esp_partition_t*,int,int){ return ESP_OK; }
int esp_partition_write(const esp_partition_t*,int,const void*,int){ return ESP_OK; }
namespace esphome {
namespace wifi { int *global_wifi_component; }
uint32_t millis(){ return now / 1000; }
uint32_t crc32(uint32_t crc,const uint8_t*,size_t len){ return crc + len; }
template<class T> std::optional<T> parse_number(int n){
  if(n<0) return {};
  return T(n);
}
namespace http_request {
enum class HttpReadStatus { OK, TIMEOUT };
struct HttpContainer {
  int status_code=200;
  size_t content_length=960000, pos=0, stop=960000;
  int checksum=960000;
  size_t get_bytes_read(){ return pos; }
  int get_response_header(const std::string &name){ return name=="x-frame-crc32"?checksum:15; }
};
struct Read { HttpReadStatus status; int error_code; };
Read http_read_fully(HttpContainer *r,uint8_t*,size_t n,size_t,int){
  if(r->pos>=r->stop) return {HttpReadStatus::TIMEOUT,0};
  r->pos+=n;
  return {HttpReadStatus::OK,0};
}
}
}
struct Panel {
CPP
sed -n '/^  static constexpr auto MASTER/,/^  void setup()/p' firmware/portrait.h | sed '$d'
sed -n '/^  bool ready{}, maintenance{}/,/^  uint32_t sleep_ms()/p' firmware/portrait.h | sed '$d'
cat <<'CPP'
};
int main(){
  static_assert(Panel::TOUCH == GPIO_NUM_32);
  Panel schedule;
  assert(std::string(schedule.last_header(100, 200, false)) == "200");
  assert(std::string(schedule.last_header(100, 200, true)) == "100");
  assert(std::string(schedule.last_header(300, 200, false)) == "300");
  esp_partition_t partition{};
  schedule.flash_ = &partition;
  for (int stop : {4096, 933888, 960000}) {
    esphome::http_request::HttpContainer resp;
    resp.stop = stop;
    schedule.begin_check();
    schedule.wifi_stopped_ = true;
    schedule.download(&resp);
    assert(schedule.ready == (stop==960000) && schedule.failed() == !schedule.ready);
    if (schedule.ready) assert(!schedule.wifi_stopped());
    assert(schedule.image_crc == (schedule.ready ? 960000u : 0u));
    if (!schedule.ready) assert(schedule.result().find(std::to_string(stop)) != std::string::npos);
  }
  esphome::http_request::HttpContainer corrupt;
  corrupt.checksum = 0;
  schedule.begin_check();
  schedule.download(&corrupt);
  assert(schedule.failed() && schedule.result().find("Prüfsumme") != std::string::npos);
  Panel empty; empty.pins_ok_ = empty.init_pins(); empty.launch(false);
  assert(!empty.running() && !empty.ready && !pin[33] && commands.empty() && !transitions);
  for (auto mode : {RESET_LOW, PULSE, OK, PCNT_FAIL}) {
    fault = mode; now = transitions = 0;
    Panel p; p.pins_ok_ = p.init_pins(); p.launch(true);
    assert(!p.running() && !pin[33] && !bus && commands.empty() && !counting && !units && !channels);
    if (mode == PCNT_FAIL) { assert(p.result().find("Fehler") == 0 && !transitions); continue; }
    assert(pull == GPIO_FLOATING);
    assert(p.result().find("off=10 rst=11") != std::string::npos && p.result().size() <= 255);
    assert(p.result().find("pwr=1") != std::string::npos);
    assert((p.result().find("Pi0") != std::string::npos) == (mode != OK));
    assert(p.result().find(mode == PULSE ? "rise=2/1/0" : "rise=2/0/0") != std::string::npos);
    assert(transitions == (mode == OK ? 6 : 10) && now >= (mode == OK ? 71000000 : 112000000));
  }
  for (auto f : {OK, SPIKE, RESET_LOW, NO_POWER, RADIO_ON, BUS_FAIL, BUS_GLITCH, READ_FAIL, TX_FAIL, PON_LOW, PON_HIGH,
                 NEVER_STARTED, STILL_REFRESHING, TOO_SHORT, POF_LOW, TASK_FAIL}) {
    fault = f; now = rows = transitions = 0; commands.clear();
    Panel p; p.pins_ok_ = p.init_pins(); p.wifi_stopped_ = f != RADIO_ON; p.ready = true; p.launch(false);
    const bool success = f == OK || f == SPIKE;
    assert(!p.running() && !bus && !pin[33] && !pin[26] && p.ready == success);
    assert(!p.result().empty() && p.result().size() <= 128);
    if (f == RESET_LOW) assert(p.result().find("01010") != std::string::npos);
    if (f == RADIO_ON) assert(transitions == 0 && commands.empty());
    if (f == NO_POWER) assert(p.result().find("PWR vor Resetfreigabe") != std::string::npos);
    if (success) assert(p.result().find("PWR 11") != std::string::npos);
    if (f == RESET_LOW || f == NO_POWER || f == BUS_FAIL || f == BUS_GLITCH || f == TASK_FAIL)
      assert(commands.empty());
    if (f == READ_FAIL || f == TX_FAIL) assert(commands.back() == 0x10);
    if (f == PON_LOW) assert(commands.back() == 0x04 && p.pon_ms_ >= 5000);
    if (f == PON_HIGH) assert(commands.back() == 0x04 && p.stage_ == std::string("PON-Start"));
    if (f == NEVER_STARTED || f == STILL_REFRESHING) assert(commands.back() == 0x12);
    if (f == POF_LOW) assert(commands.back() == 0x02);
    if (success) assert(commands.size() == 22 && rows == 3200 && p.refresh_ms_ >= 18700);
  }
  puts("Panel OK: probe, reset gate, 3200 rows, CS, commands, timeouts and shutdown");
}
CPP
} > "$dir/check.cpp"
"${CXX:-c++}" -std=c++17 "$dir/check.cpp" -o "$dir/check"
"$dir/check"
