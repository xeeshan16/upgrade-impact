import Server from "webpack-dev-server";
import { devServer } from "./devserver.config";

export const server = new Server(devServer);
