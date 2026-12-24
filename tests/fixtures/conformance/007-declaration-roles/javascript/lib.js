export class Gauge {
  constructor() { this._level = 0; }
  get level() { return this._level; }
  set level(value) { this._level = value; }
  static get unit() { return 'm'; }
  reset() { this._level = 0; }
}
const settings = { get size() { return 1; } };
