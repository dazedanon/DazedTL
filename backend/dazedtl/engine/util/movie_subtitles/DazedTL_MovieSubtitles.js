//=============================================================================
// DazedTL_MovieSubtitles.js
//=============================================================================
/*:
 * @plugindesc Shows English subtitles over the game's movies from a .vtt
 * file beside each movie.
 * @author DazedTL
 * @help When the game plays a movie, such as movies/<name>.webm, this script
 * reads <name>.vtt beside it, if there is one, and draws its lines over the
 * movie, timed from the movie's own clock. The movie file is never changed.
 *
 * An RPG Maker MV or MZ game loads it from js/plugins.js, after its own
 * plugins, and it follows the engine's movie player. Any other game that
 * plays its movies as video elements in a page, as a TyranoScript game does,
 * loads it from index.html, and it follows every video the page plays.
 * Written in ES5, since early MV games ship an old NW.js.
 */
(function() {
    'use strict';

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

    // One per movie the game plays: { video, cues, box, text, frame } and
    // what the game says of it, playing() while it plays this movie there,
    // visible() while it shows it, and the game's font.
    var shows = [];

    function stop(show) {
        var index = shows.indexOf(show);
        if (index < 0) return;
        shows.splice(index, 1);
        if (show.frame) window.cancelAnimationFrame(show.frame);
        if (show.box && show.box.parentNode) {
            show.box.parentNode.removeChild(show.box);
        }
    }

    function stopAll() {
        while (shows.length) stop(shows[0]);
    }

    /** The rectangle the movie's picture fills inside the video element,
     * which letterboxes a movie of another shape, in the layout pixels of
     * the element that positions the video, so a page that scales its
     * screen scales the subtitles with it. */
    function pictureRect(video) {
        var width = video.offsetWidth;
        var height = video.offsetHeight;
        if (video.videoWidth && video.videoHeight) {
            var scale = Math.min(width / video.videoWidth, height / video.videoHeight);
            width = video.videoWidth * scale;
            height = video.videoHeight * scale;
        }
        return {
            left: video.offsetLeft + (video.offsetWidth - width) / 2,
            top: video.offsetTop + (video.offsetHeight - height) / 2,
            width: width,
            height: height
        };
    }

    /** The subtitle box of a video: the next element after it, at its own
     * depth, so it draws above the movie and below what the game draws over
     * the movie. */
    function makeBox(show) {
        var box = document.createElement('div');
        box.className = 'DazedTLMovieSubtitles';
        var style = box.style;
        style.position = 'absolute';
        style.margin = '0';
        style.pointerEvents = 'none';
        style.textAlign = 'center';
        style.color = '#ffffff';
        style.fontFamily = (show.font ? show.font + ', ' : '') + 'sans-serif';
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
        show.video.parentNode.insertBefore(box, show.video.nextSibling);
        return box;
    }

    function update(show) {
        var video = show.video;
        if (!show.playing() || video.ended) {
            stop(show);
            return;
        }
        var text = show.visible() ? cueAt(show.cues, video.currentTime) : '';
        if (text && !show.box) show.box = makeBox(show);
        if (show.box) {
            if (show.box.parentNode !== video.parentNode) {
                // The game moved the video in the page.
                video.parentNode.insertBefore(show.box, video.nextSibling);
            }
            var rect = pictureRect(video);
            var style = show.box.style;
            var depth = window.getComputedStyle(video).zIndex;
            style.zIndex = depth === 'auto' ? '' : depth;
            style.left = rect.left + 'px';
            style.width = rect.width + 'px';
            style.top = rect.top + 'px';
            style.height = rect.height + 'px';
            style.padding = '0 ' + Math.round(rect.width * 0.05) + 'px';
            style.paddingBottom = Math.round(rect.height * 0.06) + 'px';
            style.fontSize = Math.max(12, Math.round(rect.height * 0.06)) + 'px';
            style.display = text ? 'flex' : 'none';
            if (show.text !== text) {
                show.box.textContent = text;
                show.text = text;
            }
        }
        show.frame = window.requestAnimationFrame(function() { update(show); });
    }

    var files = {}; // A subtitle file's cues by its path, [] for no file.

    /** Gives `then` the cues of the subtitle file beside the movie at
     * `src`, read once. No file means no subtitles. */
    function read(src, then) {
        var path = String(src).replace(/[?#].*$/, '').replace(/\.[^.\/]+$/, '') + '.vtt';
        if (files[path]) {
            then(files[path]);
            return;
        }
        var request = new XMLHttpRequest();
        var done = function(text) {
            files[path] = text ? parseVtt(text) : [];
            then(files[path]);
        };
        request.open('GET', path);
        request.overrideMimeType('text/plain; charset=utf-8');
        request.onload = function() {
            var ok = request.status === 200 || (request.status === 0 && request.responseText);
            done(ok ? request.responseText : '');
        };
        request.onerror = function() { done(''); };
        request.send();
    }

    /** Shows the subtitles of the movie at `src` over `show.video` while
     * the game plays it there. */
    function start(src, show) {
        show.cues = null;
        show.box = null;
        show.text = null;
        show.frame = 0;
        shows.push(show);
        read(src, function(cues) {
            if (shows.indexOf(show) < 0) return; // Stopped while its file loaded.
            if (!cues.length || !show.playing()) {
                stop(show);
                return;
            }
            show.cues = cues;
            update(show);
        });
    }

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

    if (engine) {
        // The engine's play starts every movie, Play Movie and plugins
        // alike, and runs again when a load is retried.
        var play = engine.owner[engine.play];
        engine.owner[engine.play] = function(src) {
            play.apply(this, arguments);
            stopAll();
            start(src, {
                video: engine.element(),
                playing: engine.playing,
                visible: engine.visible,
                font: engine.font()
            });
        };

        // The engine hides the video when it ends or fails; skip plugins
        // hide it too. The frame loop also stops once the video is hidden,
        // whatever hid it.
        var visibility = engine.owner[engine.visibility];
        engine.owner[engine.visibility] = function(videoVisible) {
            visibility.apply(this, arguments);
            if (!videoVisible) stopAll();
        };
        return;
    }

    // Any other game: every video element the page plays. A media event
    // never bubbles, but the page hears it on its way down to the video.
    function source(video) {
        return video.currentSrc || video.src || '';
    }

    function gameFont() {
        // TyranoScript's font for the game's text, where the page has one.
        try {
            return window.TYRANO.kag.config.userFace || '';
        } catch (e) {
            return '';
        }
    }

    document.addEventListener('playing', function(event) {
        var video = event.target;
        if (!video || video.tagName !== 'VIDEO') return;
        var src = source(video);
        if (!src) return;
        for (var i = 0; i < shows.length; i++) {
            if (shows[i].video === video) {
                if (shows[i].src === src) return;
                stop(shows[i]);
                break;
            }
        }
        start(src, {
            video: video,
            src: src,
            playing: function() {
                return document.documentElement.contains(video) && source(video) === src;
            },
            visible: function() { return video.offsetWidth > 0 && video.offsetHeight > 0; },
            font: gameFont()
        });
    }, true);
})();
