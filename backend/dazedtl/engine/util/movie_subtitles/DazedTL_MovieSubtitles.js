//=============================================================================
// DazedTL_MovieSubtitles.js
//=============================================================================
/*:
 * @plugindesc Shows English subtitles over the game's movies from a .vtt
 * file beside each movie.
 * @author DazedTL
 * @help When the game plays movies/<name>.webm or .mp4, this plugin reads
 * movies/<name>.vtt, if there is one, and draws its lines over the movie,
 * timed from the movie's own clock. The movie file is never changed.
 * js/plugins.js loads it after the game's own plugins. Written in ES5, since
 * early MV games ship an old NW.js.
 */
(function() {
    'use strict';

    // ---------------------------------------------------------------- engine

    // MV plays movies through Graphics, MZ through its Video class; both put
    // one <video> element above the game's canvas.
    var engine = null;
    if (typeof Graphics !== 'undefined' && Graphics._playVideo) {
        engine = {
            owner: Graphics,
            play: '_playVideo',
            visibility: '_updateVisibility',
            element: function() { return Graphics._video; },
            playing: function() {
                return !!Graphics._video && (Graphics._videoLoading || Graphics._isVideoVisible());
            },
            visible: function() { return Graphics._isVideoVisible(); },
            font: function() { return 'GameFont'; }
        };
    } else if (typeof Video === 'function' && Video.play && Video._updateVisibility) {
        engine = {
            owner: Video,
            play: 'play',
            visibility: '_updateVisibility',
            element: function() { return Video._element; },
            playing: function() { return Video.isPlaying(); },
            visible: function() { return Video._isVisible(); },
            font: function() {
                return typeof $gameSystem !== 'undefined' && $gameSystem && $gameSystem.mainFontFace
                    ? $gameSystem.mainFontFace() : 'rmmz-mainfont';
            }
        };
    }
    if (!engine) return;

    // ---------------------------------------------------------------- parse

    function seconds(stamp) {
        var parts = stamp.split(':');
        var total = 0;
        for (var i = 0; i < parts.length; i++) {
            total = total * 60 + parseFloat(parts[i].replace(',', '.'));
        }
        return total;
    }

    function unescape(text) {
        return text.replace(/<[^>]*>/g, '')
            .replace(/&lt;/g, '<').replace(/&gt;/g, '>')
            .replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&');
    }

    /** The cues of a WebVTT text as [{start, end, text}], sorted by start. */
    function parseVtt(text) {
        var blocks = text.replace(/^﻿/, '').replace(/\r\n?/g, '\n').split(/\n{2,}/);
        var cues = [];
        var timing = /^\s*((?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})\s+-->\s+((?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})/;
        for (var i = 0; i < blocks.length; i++) {
            var lines = blocks[i].split('\n');
            for (var j = 0; j < lines.length; j++) {
                var match = timing.exec(lines[j]);
                if (match) {
                    var body = unescape(lines.slice(j + 1).join('\n')).replace(/^\s+|\s+$/g, '');
                    if (body) {
                        cues.push({ start: seconds(match[1]), end: seconds(match[2]), text: body });
                    }
                    break;
                }
            }
        }
        cues.sort(function(a, b) { return a.start - b.start; });
        return cues;
    }

    function cueAt(cues, time) {
        var shown = [];
        for (var i = 0; i < cues.length && cues[i].start <= time; i++) {
            if (time < cues[i].end) shown.push(cues[i].text);
        }
        return shown.join('\n');
    }

    // ---------------------------------------------------------------- show

    var current = null; // { cues, box, text, frame }
    var plays = 0; // Counts movies started, so a late file starts no other's.

    function stop() {
        if (!current) return;
        if (current.frame) window.cancelAnimationFrame(current.frame);
        if (current.box && current.box.parentNode) {
            current.box.parentNode.removeChild(current.box);
        }
        current = null;
    }

    /** The rectangle the movie's picture fills inside the video element,
     * which letterboxes a movie of another shape. */
    function pictureRect(video) {
        var rect = video.getBoundingClientRect();
        var width = rect.width;
        var height = rect.height;
        if (video.videoWidth && video.videoHeight) {
            var scale = Math.min(rect.width / video.videoWidth, rect.height / video.videoHeight);
            width = video.videoWidth * scale;
            height = video.videoHeight * scale;
        }
        return {
            left: rect.left + (rect.width - width) / 2,
            top: rect.top + (rect.height - height) / 2,
            width: width,
            height: height
        };
    }

    function makeBox() {
        var box = document.createElement('div');
        box.id = 'DazedTLMovieSubtitles';
        var style = box.style;
        style.position = 'absolute';
        style.zIndex = 2; // The video's own; later in the page, so above it.
        style.pointerEvents = 'none';
        style.textAlign = 'center';
        style.color = '#ffffff';
        style.fontFamily = engine.font() + ', sans-serif';
        style.fontWeight = 'bold';
        style.whiteSpace = 'pre-line';
        style.lineHeight = '1.25';
        style.boxSizing = 'border-box';
        style.flexDirection = 'column';
        style.justifyContent = 'flex-end';
        var outline = [];
        for (var i = 0; i < 16; i++) {
            var angle = i * Math.PI / 8;
            outline.push((Math.cos(angle) * 2.5).toFixed(1) + 'px ' +
                (Math.sin(angle) * 2.5).toFixed(1) + 'px 0 #000');
        }
        style.textShadow = outline.join(', ');
        document.body.appendChild(box);
        return box;
    }

    function update() {
        var state = current;
        if (!state) return;
        var video = engine.element();
        if (!engine.playing() || video.ended) {
            stop();
            return;
        }
        var text = engine.visible() ? cueAt(state.cues, video.currentTime) : '';
        if (text && !state.box) state.box = makeBox();
        if (state.box) {
            var rect = pictureRect(video);
            var style = state.box.style;
            style.left = rect.left + window.pageXOffset + 'px';
            style.width = rect.width + 'px';
            style.top = rect.top + window.pageYOffset + 'px';
            style.height = rect.height + 'px';
            style.padding = '0 ' + Math.round(rect.width * 0.05) + 'px';
            style.paddingBottom = Math.round(rect.height * 0.06) + 'px';
            style.fontSize = Math.max(12, Math.round(rect.height * 0.06)) + 'px';
            style.display = text ? 'flex' : 'none';
            if (state.text !== text) {
                state.box.textContent = text;
                state.text = text;
            }
        }
        state.frame = window.requestAnimationFrame(update);
    }

    function start(cues) {
        stop();
        if (!cues.length) return;
        current = { cues: cues, box: null, text: null, frame: 0 };
        update();
    }

    /** Reads the subtitles beside the movie at `src`, then starts them if
     * that movie is still the one playing. No file means no subtitles. */
    function load(src) {
        var play = plays;
        var path = String(src).replace(/\.[^.\/]+$/, '') + '.vtt';
        var request = new XMLHttpRequest();
        request.open('GET', path);
        request.overrideMimeType('text/plain; charset=utf-8');
        request.onload = function() {
            var ok = request.status === 200 || (request.status === 0 && request.responseText);
            if (ok && play === plays && engine.playing()) {
                start(parseVtt(request.responseText));
            }
        };
        request.onerror = function() {};
        request.send();
    }

    // ---------------------------------------------------------------- hook

    // The engine's play starts every movie, Play Movie and plugins alike,
    // and runs again when a load is retried.
    var play = engine.owner[engine.play];
    engine.owner[engine.play] = function(src) {
        play.apply(this, arguments);
        stop();
        plays++;
        load(src);
    };

    // The engine hides the video when it ends or fails; skip plugins hide
    // it too. The frame loop also stops once the video is hidden, whatever
    // hid it.
    var visibility = engine.owner[engine.visibility];
    engine.owner[engine.visibility] = function(videoVisible) {
        visibility.apply(this, arguments);
        if (!videoVisible) stop();
    };
})();
