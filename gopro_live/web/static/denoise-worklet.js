'use strict';

class GoProDenoiseProcessor extends AudioWorkletProcessor {
  static get parameterDescriptors() {
    return [
      {
        name: 'amount',
        defaultValue: 0,
        minValue: 0,
        maxValue: 1,
        automationRate: 'k-rate',
      },
    ];
  }

  constructor() {
    super();
    this.envelope = 0;
    this.gain = 1;
    this.levelAttack = Math.exp(-1 / (0.005 * sampleRate));
    this.levelRelease = Math.exp(-1 / (0.12 * sampleRate));
    this.gainAttack = Math.exp(-1 / (0.005 * sampleRate));
    this.gainRelease = Math.exp(-1 / (0.12 * sampleRate));
  }

  process(inputs, outputs, parameters) {
    const input = inputs[0];
    const output = outputs[0];
    if (!input || !output || input.length === 0 || output.length === 0) return true;
    const frames = input[0] ? input[0].length : 0;
    if (!frames) return true;
    const amountRaw = parameters.amount && parameters.amount.length > 0 ? parameters.amount[0] : 0;
    const amount = Math.max(0, Math.min(1, amountRaw));
    if (amount <= 0) {
      for (let ch = 0; ch < output.length; ch += 1) {
        const src = input[Math.min(ch, input.length - 1)];
        const dst = output[ch];
        if (src && dst) {
          for (let i = 0; i < frames; i += 1) dst[i] = src[i];
        } else if (dst) {
          dst.fill(0);
        }
      }
      return true;
    }

    const thresholdDb = -55 + 15 * amount;
    const maxReductionDb = -(18 + 6 * amount);
    const kneeDb = 8;
    const levelAttack = this.levelAttack;
    const levelRelease = this.levelRelease;
    const gainAttack = this.gainAttack;
    const gainRelease = this.gainRelease;
    let envelope = this.envelope;
    let gain = this.gain;

    for (let i = 0; i < frames; i += 1) {
      let peak = 0;
      for (let ch = 0; ch < input.length; ch += 1) {
        const sample = input[ch] ? Math.abs(input[ch][i]) : 0;
        if (sample > peak) peak = sample;
      }
      if (peak > envelope) {
        envelope = levelAttack * envelope + (1 - levelAttack) * peak;
      } else {
        envelope = levelRelease * envelope + (1 - levelRelease) * peak;
      }
      const levelDb = 20 * Math.log10(envelope > 1e-7 ? envelope : 1e-7);
      let targetGainDb = 0;
      if (levelDb < thresholdDb) {
        const below = thresholdDb - levelDb;
        if (below >= kneeDb) {
          targetGainDb = maxReductionDb;
        } else {
          const t = below / kneeDb;
          const smooth = t * t * (3 - 2 * t);
          targetGainDb = maxReductionDb * smooth;
        }
      }
      const targetGain = Math.pow(10, targetGainDb / 20);
      if (targetGain > gain) {
        gain = gainAttack * gain + (1 - gainAttack) * targetGain;
      } else {
        gain = gainRelease * gain + (1 - gainRelease) * targetGain;
      }
      for (let ch = 0; ch < output.length; ch += 1) {
        const src = input[Math.min(ch, input.length - 1)];
        const dst = output[ch];
        if (src && dst) dst[i] = src[i] * gain;
        else if (dst) dst[i] = 0;
      }
    }

    this.envelope = envelope;
    this.gain = gain;
    return true;
  }
}

registerProcessor('gopro-denoise', GoProDenoiseProcessor);
