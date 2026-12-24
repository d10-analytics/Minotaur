function helper() {}
const instance = class { field = helper(); };
const staticView = class { static s = helper(); };
