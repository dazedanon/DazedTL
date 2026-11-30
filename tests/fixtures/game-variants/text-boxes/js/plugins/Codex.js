/*:
 * @target MV MZ
 * @plugindesc 図鑑: a screen of the party's items, with a help window half
 * the screen wide, narrower than the item screen's, and a window that draws
 * the selected item's <infowindow:...> note.
 */
(function () {
  var mz = Utils.RPGMAKER_NAME === "MZ";
  // A window's place: MZ takes a rectangle, MV its numbers.
  function place(Base, self, x, y, width, height) {
    if (mz)
      Base.prototype.initialize.call(self, new Rectangle(x, y, width, height));
    else Base.prototype.initialize.call(self, x, y, width, height);
  }

  function Window_CodexHelp() {
    this.initialize.apply(this, arguments);
  }
  Window_CodexHelp.prototype = Object.create(Window_Help.prototype);
  Window_CodexHelp.prototype.constructor = Window_CodexHelp;
  Window_CodexHelp.prototype.initialize = function () {
    var width = Math.floor(Graphics.boxWidth / 2);
    if (mz) {
      Window_Help.prototype.initialize.call(
        this,
        new Rectangle(0, 0, width, this.fittingHeight(2)),
      );
    } else {
      Window_Help.prototype.initialize.call(this, 2);
      this.width = width;
      this.createContents();
    }
  };

  function Window_CodexList() {
    this.initialize.apply(this, arguments);
  }
  Window_CodexList.prototype = Object.create(Window_ItemList.prototype);
  Window_CodexList.prototype.constructor = Window_CodexList;
  Window_CodexList.prototype.initialize = function (y) {
    place(
      Window_ItemList,
      this,
      0,
      y,
      Math.floor(Graphics.boxWidth / 2),
      Graphics.boxHeight - y,
    );
    this.setCategory("item");
  };
  Window_CodexList.prototype.maxCols = function () {
    return 1;
  };
  Window_CodexList.prototype.updateHelp = function () {
    Window_ItemList.prototype.updateHelp.call(this);
    if (this._noteWindow) this._noteWindow.setItem(this.item());
  };

  function Window_CodexNote() {
    this.initialize.apply(this, arguments);
  }
  Window_CodexNote.prototype = Object.create(Window_Base.prototype);
  Window_CodexNote.prototype.constructor = Window_CodexNote;
  Window_CodexNote.prototype.initialize = function () {
    var width = Math.floor(Graphics.boxWidth / 2);
    place(Window_Base, this, width, 0, width, Graphics.boxHeight);
  };
  Window_CodexNote.prototype.setItem = function (item) {
    var found = item && /<infowindow:([\s\S]*?)>/.exec(item.note || "");
    this.contents.clear();
    if (found)
      this.drawTextEx(
        found[1],
        mz ? this.itemPadding() : this.textPadding(),
        0,
      );
  };

  function Scene_Codex() {
    this.initialize.apply(this, arguments);
  }
  window.Scene_Codex = Scene_Codex;
  Scene_Codex.prototype = Object.create(Scene_MenuBase.prototype);
  Scene_Codex.prototype.constructor = Scene_Codex;
  Scene_Codex.prototype.create = function () {
    Scene_MenuBase.prototype.create.call(this);
    this._helpWindow = new Window_CodexHelp();
    this.addWindow(this._helpWindow);
    this._noteWindow = new Window_CodexNote();
    this.addWindow(this._noteWindow);
    this._listWindow = new Window_CodexList(this._helpWindow.height);
    this._listWindow._noteWindow = this._noteWindow;
    this._listWindow.setHelpWindow(this._helpWindow);
    this._listWindow.setHandler("cancel", this.popScene.bind(this));
    this.addWindow(this._listWindow);
    this._listWindow.refresh();
    this._listWindow.activate();
    this._listWindow.select(0);
  };
})();
