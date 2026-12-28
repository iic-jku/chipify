# Plan: show buses in the waveform plots

Status: implemented. Planned against `0189d4d`. Where the code differs from the first draft, this
text describes the code.

## Goal

A bus such as `out[3..0]` is recorded as unrelated signals, `out3` to `out0`, and an overlay draws
them on top of each other: nobody can read a code from four curves that all sit at 0 V or at the
supply. A bus should read as one signal: a value for a digital bus, one compact lane for an analog
one, and signals stacked vertically over a shared time axis.

## Facts the design rests on

Checked on recorded transients of a 4-bit converter: 128 mismatch runs of its input and output
code, and one run that saved its 16 comparator outputs.

| Fact | Consequence |
|---|---|
| xschem writes `out[3..0]` as `out3` … `out0`, without brackets | Buses are recognised from numbered names |
| The comparator outputs sit at 0 or the supply for 99.9 % of the time, like the code | Levels cannot tell which bus should be a value |
| The comparator outputs fill up from bit 0 for 100 % of the time, the code for 48 % | A comparator bank can be recognised and is drawn as waveforms |
| Interpolating each bit's edge separately adds 1,792 false values shorter than 1 ns | Bits that switch between the same two time points are one change |
| Redrawing 17 lanes took 780 ms with complete axes per lane, 196 ms with a shared axis and grid | Lanes share the axis |

## What it does

- **Layout: Overlay / Stacked** in the Plots tab, the dashboard cell and the Schematic tab's panel,
  for transient and DC sweep. *Overlay* is the default and unchanged.
- **Stacked:** one lane per analog signal or bus in the order of the signal list, then one block
  with a row per digital signal.
- **Up to 8 runs** a digital bus has a row of value boxes per run; above that it is a lane with the
  value as a staircase for every run, so no run is left out.
- **An analog bus** has all bits in one lane, coloured from the lowest to the highest bit. With
  *Group by*, the colour means the group.
- **Formats:** automatic, hex, unsigned, signed, binary, analog, one lane per bit, logic. The same
  right-click menu sets threshold and bit order.
- **All bits** in the Schematic tab captures a whole bus at once and opens the panel stacked.

## Rules

- **A bus** is the same name with consecutive numbers and at least two bits: `v(out3)`, `out3`,
  `out[3]`, `out<3>`, `x1.b3`. Currents and automatic names (`net1`) are never one. With a missing
  bit the signals stay single. `vin1` and `vin2` count as a bus too; `format: bits` separates them.
- **Bit order:** the highest number is the most significant bit; `reverse: true` turns it around.
- **Threshold:** half of the highest level of any bit in that run, which follows a swept supply;
  below 0.2 V everything is 0. The datasheet may set volts or an expression of the parameters.
- **Automatic format**, once for all loaded runs: analog when the bits are between the levels for
  more than 10 % of the time, or when it is a comparator bank (at least 4 bits and 3 states, filled
  from bit 0 for at least 95 % of the time); hex otherwise.
- **Value texts** appear where the box is wide enough, at most 400 at a time, widest first, and are
  placed again on every draw. The hover always shows the value.

Settings are stored in the datasheet, so every plot and report agrees:

```yaml
buses:
  out: {format: unsigned, threshold: VDD/2}
  x1.b: {format: binary}
```

## Not included

- A comparator bank as the number of ones.
- Marking levels between 0 and 1 as unknown.
- Measurements on a bus, such as DNL or INL from the code edges.
- A whole bus as one entry of the captured signals, reordering lanes by dragging.
- Stacked lanes for Bode, noise and spectrum.
