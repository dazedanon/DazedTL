/*:
 * @target MV MZ
 * @plugindesc 用語辞典: a stand-in for Triacontane's SceneGlossary. Its
 * screen reads the glossary the game chose before opening it, as the menu
 * command and the GLOSSARY_CALL plugin command do, and draws the selected
 * item's <SG説明:...> note.
 */
(function () {
  var mz = Utils.RPGMAKER_NAME === "MZ";
  // A window's place: MZ takes a rectangle, MV its numbers.
  function place(Base, self, x, y, width, height) {
    if (mz)
      Base.prototype.initialize.call(self, new Rectangle(x, y, width, height));
    else Base.prototype.initialize.call(self, x, y, width, height);
  }
  var glossaries = [{ GlossaryType: 1, BackPicture: "" }];

  // As SceneGlossary keeps them: the glossary chosen, then each list's place.
  Game_Party.prototype.clearGlossaryIndex = function () {
    this._glossaryListIndex = 0;
  };
  Game_Party.prototype.setSelectedGlossaryType = function (type, index) {
    this._glossarySetting =
      glossaries.filter(function (glossary) {
        return glossary.GlossaryType === type;
      })[0] ||
      glossaries[index] ||
      glossaries[0];
  };
  Game_Party.prototype.getGlossaryBackPicture = function () {
    return this._glossarySetting.BackPicture;
  };

  function Window_GlossaryList() {
    this.initialize.apply(this, arguments);
  }
  Window_GlossaryList.prototype = Object.create(Window_ItemList.prototype);
  Window_GlossaryList.prototype.constructor = Window_GlossaryList;
  Window_GlossaryList.prototype.initialize = function (y) {
    place(Window_ItemList, this, 0, y, 240, Graphics.boxHeight - y);
    this.setCategory("item");
  };
  Window_GlossaryList.prototype.maxCols = function () {
    return 1;
  };
  // Choosing a row draws its entry, as SceneGlossary's list does.
  Window_GlossaryList.prototype.select = function (index) {
    Window_ItemList.prototype.select.call(this, index);
    if (this._glossaryWindow) this._glossaryWindow.setItem(this.item());
  };

  function Window_Glossary() {
    this.initialize.apply(this, arguments);
  }
  Window_Glossary.prototype = Object.create(Window_Base.prototype);
  Window_Glossary.prototype.constructor = Window_Glossary;
  Window_Glossary.prototype.initialize = function (y) {
    place(
      Window_Base,
      this,
      240,
      y,
      Graphics.boxWidth - 240,
      Graphics.boxHeight - y,
    );
  };
  Window_Glossary.prototype.setItem = function (item) {
    var found = item && /<SG説明:([\s\S]*?)>/.exec(item.note || "");
    this.contents.clear();
    if (found)
      this.drawTextEx(
        found[1],
        mz ? this.itemPadding() : this.textPadding(),
        0,
      );
  };

  function Scene_Glossary() {
    this.initialize.apply(this, arguments);
  }
  window.Scene_Glossary = Scene_Glossary;
  Scene_Glossary.prototype = Object.create(Scene_MenuBase.prototype);
  Scene_Glossary.prototype.constructor = Scene_Glossary;
  // Opened without a glossary chosen, this stops the game with "Cannot read
  // properties of undefined (reading 'BackPicture')", as SceneGlossary does.
  Scene_Glossary.prototype.createBackground = function () {
    $gameParty.getGlossaryBackPicture();
    Scene_MenuBase.prototype.createBackground.call(this);
  };
  Scene_Glossary.prototype.create = function () {
    Scene_MenuBase.prototype.create.call(this);
    this.createHelpWindow();
    this._glossaryWindow = new Window_Glossary(this._helpWindow.height);
    this.addWindow(this._glossaryWindow);
    this._listWindow = new Window_GlossaryList(this._helpWindow.height);
    this._listWindow._glossaryWindow = this._glossaryWindow;
    this._listWindow.setHandler("cancel", this.popScene.bind(this));
    this.addWindow(this._listWindow);
    this._listWindow.refresh();
    this._listWindow.activate();
    this._listWindow.select(0);
  };
})();
