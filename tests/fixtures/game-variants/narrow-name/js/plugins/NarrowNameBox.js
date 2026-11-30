/*:
 * @target MV MZ
 * @plugindesc A name box 120 pixels wide whatever the name, as some games
 * fix it for the Japanese: MZ's own, or text-boxes' NameBox on MV.
 */
(function () {
  Window_NameBox.prototype.windowWidth = function () {
    return this._name ? 120 : 0;
  };
})();
