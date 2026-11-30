/*:
 * @target MV MZ
 * @plugindesc A screen that stops the game as it opens, as a plugin's screen
 * may when it is opened without what the game sets up first.
 */
(function () {
  function Scene_Broken() {
    this.initialize.apply(this, arguments);
  }
  window.Scene_Broken = Scene_Broken;
  Scene_Broken.prototype = Object.create(Scene_MenuBase.prototype);
  Scene_Broken.prototype.constructor = Scene_Broken;
  Scene_Broken.prototype.create = function () {
    Scene_MenuBase.prototype.create.call(this);
    throw new Error("Scene_Broken needs a quest the game never set up.");
  };
})();
