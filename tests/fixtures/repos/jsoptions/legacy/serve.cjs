const WDS = require("webpack-dev-server");
const { makeOptions } = require("./options.cjs");

const base = makeOptions();
const setup = { onAfterSetupMiddleware() {} };
new WDS({ ...base, open: true }, null);
new WDS(setup, null);
