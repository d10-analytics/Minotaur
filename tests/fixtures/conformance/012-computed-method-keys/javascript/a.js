function pick() {}
function helper() {}
class Box { [pick()]() { helper(); } }
function main() { const Expr = class { [pick()]() { helper(); } }; }
