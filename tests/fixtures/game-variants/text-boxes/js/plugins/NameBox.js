/*:
 * @target MV
 * @plugindesc RPG Maker MZ's name box on MV's engine: a message's speaker, the
 * fifth parameter of its Show Text command, shows in a box of its own above
 * the message, as wide as the name. MZ has this box already.
 */
(function () {
  if (Utils.RPGMAKER_NAME === "MZ") return;
  var clear = Game_Message.prototype.clear;
  Game_Message.prototype.clear = function () {
    clear.call(this);
    this._speakerName = "";
  };
  Game_Message.prototype.setSpeakerName = function (name) {
    this._speakerName = name || "";
  };
  Game_Message.prototype.speakerName = function () {
    return this._speakerName || "";
  };
  var command101 = Game_Interpreter.prototype.command101;
  Game_Interpreter.prototype.command101 = function () {
    if (!$gameMessage.isBusy()) $gameMessage.setSpeakerName(this._params[4]);
    return command101.call(this);
  };

  function Window_NameBox() {
    this.initialize.apply(this, arguments);
  }
  window.Window_NameBox = Window_NameBox;
  Window_NameBox.prototype = Object.create(Window_Base.prototype);
  Window_NameBox.prototype.constructor = Window_NameBox;
  Window_NameBox.prototype.initialize = function (messageWindow) {
    this._messageWindow = messageWindow;
    this._name = "";
    Window_Base.prototype.initialize.call(this, 0, 0, 0, this.fittingHeight(1));
    this.openness = 0;
  };
  // As wide as the name and the window's padding, as MZ sizes it.
  Window_NameBox.prototype.windowWidth = function () {
    if (!this._name) return 0;
    var padding = this.standardPadding() + this.textPadding();
    return Math.ceil(this.textWidth(this._name)) + padding * 2;
  };
  Window_NameBox.prototype.start = function () {
    this._name = $gameMessage.speakerName();
    this.width = this.windowWidth();
    this.createContents();
    var message = this._messageWindow;
    this.x = message.x;
    this.y =
      message.y > 0 ? message.y - this.height : message.y + message.height;
    this.drawTextEx(this._name, this.textPadding(), 0);
    if (this._name) this.open();
  };

  var createSubWindows = Window_Message.prototype.createSubWindows;
  Window_Message.prototype.createSubWindows = function () {
    createSubWindows.call(this);
    this._nameBoxWindow = new Window_NameBox(this);
  };
  var subWindows = Window_Message.prototype.subWindows;
  Window_Message.prototype.subWindows = function () {
    return subWindows.call(this).concat([this._nameBoxWindow]);
  };
  var startMessage = Window_Message.prototype.startMessage;
  Window_Message.prototype.startMessage = function () {
    startMessage.call(this);
    this._nameBoxWindow.start();
  };
  var terminateMessage = Window_Message.prototype.terminateMessage;
  Window_Message.prototype.terminateMessage = function () {
    this._nameBoxWindow.close();
    terminateMessage.call(this);
  };
})();
