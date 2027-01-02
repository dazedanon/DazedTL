/*:
 * @target MV MZ
 * @plugindesc プロフィール: a menu command named for the first actor's
 * nickname, drawn with no room, and a screen whose window half the screen
 * wide draws the actor's profile a line at a time with no room either, as
 * a game's own status page may, over a sprite as narrow as the Japanese
 * that draws her nickname.
 */
(function () {
  var mz = Utils.RPGMAKER_NAME === "MZ";

  var addOriginalCommands = Window_MenuCommand.prototype.addOriginalCommands;
  Window_MenuCommand.prototype.addOriginalCommands = function () {
    addOriginalCommands.call(this);
    this.addCommand($dataActors[1].nickname, "profile", true);
  };
  var drawItem = Window_MenuCommand.prototype.drawItem;
  Window_MenuCommand.prototype.drawItem = function (index) {
    if (this.commandSymbol(index) !== "profile")
      return drawItem.call(this, index);
    var rect = mz ? this.itemLineRect(index) : this.itemRectForText(index);
    this.resetTextColor();
    this.contents.drawText(this.commandName(index), rect.x, rect.y);
  };
  var createCommandWindow = Scene_Menu.prototype.createCommandWindow;
  Scene_Menu.prototype.createCommandWindow = function () {
    createCommandWindow.call(this);
    this._commandWindow.setHandler("profile", function () {
      SceneManager.push(Scene_Profile);
    });
  };

  function Window_ProfileNotes() {
    this.initialize.apply(this, arguments);
  }
  Window_ProfileNotes.prototype = Object.create(Window_Base.prototype);
  Window_ProfileNotes.prototype.constructor = Window_ProfileNotes;
  Window_ProfileNotes.prototype.initialize = function () {
    var width = Math.floor(Graphics.boxWidth / 2);
    var height = this.fittingHeight(6);
    if (mz)
      Window_Base.prototype.initialize.call(
        this,
        new Rectangle(0, 0, width, height),
      );
    else Window_Base.prototype.initialize.call(this, 0, 0, width, height);
    this.refresh();
  };
  Window_ProfileNotes.prototype.refresh = function () {
    var lines = String($dataActors[1].profile || "").split("\n");
    this.contents.clear();
    for (var row = 0; row < lines.length; row++)
      this.contents.drawText(lines[row], 0, row * this.lineHeight());
  };

  function Scene_Profile() {
    this.initialize.apply(this, arguments);
  }
  window.Scene_Profile = Scene_Profile;
  Scene_Profile.prototype = Object.create(Scene_MenuBase.prototype);
  Scene_Profile.prototype.constructor = Scene_Profile;
  Scene_Profile.prototype.create = function () {
    Scene_MenuBase.prototype.create.call(this);
    this.addWindow(new Window_ProfileNotes());
    // A title drawn on a sprite as narrow as the Japanese, below the page.
    var title = new Sprite(new Bitmap(300, 40));
    title.bitmap.drawText($dataActors[1].nickname, 0, 0, undefined, 40);
    title.x = 24;
    title.y = Graphics.boxHeight - 80;
    this.addChild(title);
  };
  Scene_Profile.prototype.update = function () {
    Scene_MenuBase.prototype.update.call(this);
    if (Input.isTriggered("cancel") || TouchInput.isCancelled())
      this.popScene();
  };
})();
