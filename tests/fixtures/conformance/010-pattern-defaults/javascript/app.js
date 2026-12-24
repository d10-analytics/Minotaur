function topHelper() {}
function nestedHelper() {}
function loopHelper() {}
function catchTarget() {}
function key() {}
const { a = topHelper() } = obj;
function nested() { const { b = nestedHelper() } = obj; }
for (const { c = loopHelper() } of items) {}
try {} catch ({ message = catchTarget() }) {}
const { [key]: v } = obj;
