# Optional Home Assistant battery estimate

The ESPHome diagnostic **Messspannung GPIO34** reports volts at the ADC input.
It averages 64 samples per update. It does not wake the device separately.
A disconnected ADC can report arbitrary values.

If the battery is connected through a known resistor divider, a Home Assistant
template sensor can estimate charge without changing the firmware. For a
resistor from BAT to GPIO34 and a second resistor from GPIO34 to GND, the
factor is `(R_bat + R_gnd) / R_gnd`. Verify it with simultaneous measurements
of BAT and GPIO34 relative to GND. Never connect a LiPo cell directly to an
ESP32 GPIO.

The example assumes 10 kΩ and 15 kΩ respectively. **Replace these values and
the entity ID with your own.** It uses a rough curve for a single 4.2 V
lithium-ion cell, based on [TI SLUA433, Fig. 1a](https://www.ti.com/lit/an/slua433/slua433.pdf#page=2).
Load, temperature, cell type and divider error affect the result. Use it as
an indicator only. It cannot provide battery protection or charging control.

In Home Assistant, create a Template sensor on the frame device with device
class `battery`, state class `measurement` and unit `%`. Use this state template.

```jinja
{% set pin = states('sensor.photo_frame_messspannung_gpio34') | float(none) %}
{% set r_bat, r_gnd = 10, 15 %}
{% set v = pin * (r_bat + r_gnd) / r_gnd if pin is not none else none %}
{% if v is none or not 2.6 <= v <= 4.3 %}
  {{ none }}
{% elif v <= 3.00 %}
  0
{% elif v >= 4.18 %}
  100
{% else %}
  {% set curve = [(3.00, 0), (3.50, 5), (3.65, 10), (3.75, 25), (3.80, 50), (3.95, 70), (4.00, 80), (4.18, 100)] %}
  {% for high, pct in curve[1:] %}
    {% set low, prev = curve[loop.index0] %}
    {% if low < v <= high %}
      {% set estimate = prev + (v - low) * (pct - prev) / (high - low) %}
      {{ ((estimate / 5) | round(0) * 5) | int }}
    {% endif %}
  {% endfor %}
{% endif %}
```
