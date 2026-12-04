import webpack from "webpack";
import DevServer from "webpack-dev-server";
import createDevServerConfig from "../config/devServer.config.js";

const port = Number(process.env.PORT || 3000);
const compiler = webpack({});
const serverConfig = {
  ...createDevServerConfig(process.env.PROXY),
  port,
};
const server = new DevServer(serverConfig, compiler);
server.startCallback(() => console.log(`listening on ${port}`));
new DevServer(port, compiler);
