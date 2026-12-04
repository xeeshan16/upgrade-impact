import Server from "webpack-dev-server";

const options = { https: true };

export function start(options) {
  return new Server(options);
}
