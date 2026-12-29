export class RollcallError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "RollcallError";
  }
}
