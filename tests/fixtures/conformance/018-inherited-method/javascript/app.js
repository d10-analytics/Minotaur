import { Base } from './base.js';

function register(callback) {
  return callback;
}

export class Child extends Base {
  run() {
    this.shared();
    return register(this.shared);
  }
}
