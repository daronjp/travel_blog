import os
import time
import sys

from flask import Flask, request, jsonify, render_template, redirect
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, logout_user, login_required, current_user, login_user
import boto3
from botocore.config import Config
import io

from PIL import Image, ExifTags

app = Flask(__name__)

app.config.from_object(os.environ['APP_SETTINGS'])
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)
login = LoginManager(app)
login.login_view = 'login'

S3_BUCKET = os.environ.get("S3_BUCKET")
S3_KEY = os.environ.get("S3_KEY")
S3_SECRET = os.environ.get("S3_SECRET_ACCESS_KEY")

from models import Trip, Adventure, Location, Photo, User


s3_resource = boto3.resource(
   "s3",
   aws_access_key_id=S3_KEY,
   aws_secret_access_key=S3_SECRET
)

s3_client = boto3.client('s3',
                         aws_access_key_id=S3_KEY,
                         aws_secret_access_key=S3_SECRET)

# Client that signs upload URLs for the S3 Transfer Acceleration endpoint
# (trip-blog.s3-accelerate.amazonaws.com), so browsers far from us-west-2
# enter AWS's network at a nearby edge location.
s3_accel_client = boto3.client('s3',
                               region_name='us-west-2',
                               aws_access_key_id=S3_KEY,
                               aws_secret_access_key=S3_SECRET,
                               config=Config(signature_version='s3v4',
                                             s3={'use_accelerate_endpoint': True}))

bucket = s3_resource.Bucket('trip-blog')

def download_image(s3, resource):
    """ resource: name of the file to download"""
    url = s3.generate_presigned_url('get_object',
                                    Params = {'Bucket': 'trip-blog',
                                    'Key': resource}, ExpiresIn = 100)
    return url

@app.route("/trips/<id_>/adventures/new",methods=['GET', 'POST'])
def add_adventure_form(id_):
    if not current_user.is_authenticated:
        return redirect('/trips')
    if request.method == 'POST':
        name=request.form.get('name')
        summary=request.form.get('summary')
        trip_id=request.form.get('trip_id')
        published=request.form.get('published')
        try:
            adventure=Adventure(
                name=name,
                summary=summary,
                trip_id=trip_id,
                published=published
            )
            db.session.add(adventure)
            db.session.commit()
            return redirect(f'/trips/{id_}/adventures/{adventure.id}/locations/new')
        except Exception as e:
            return(str(e))
    return render_template("adventures/new.html", trip_id=id_)

@app.route("/trips/<id_>/adventures/<ida_>/locations/new",methods=['GET', 'POST'])
def add_location_form(id_, ida_):
    if not current_user.is_authenticated:
        return redirect('/trips')
    if request.method == 'POST':
        name=request.form.get('name')
        summary=request.form.get('summary')
        adventure_id=request.form.get('adventure_id')
        visit_time=request.form.get('visit_time')
        try:
            location=Location(
                name=name,
                summary=summary,
                adventure_id=adventure_id,
                visit_time=visit_time
            )
            db.session.add(location)
            db.session.commit()
            location = Location.query.order_by(Location.id.desc()).first()
            location = location.__dict__
            return redirect(f'/trips/{id_}/adventures/{ida_}/locations/{location["id"]}/photos/new')
        except Exception as e:
            return(str(e))
    return render_template("locations/new.html", adventure_id=ida_)

def photo_to_db(photo_url, subtitle, location_id):
    try:
        photo=Photo(
            photo_url=photo_url,
            subtitle=subtitle,
            location_id=location_id
        )
        db.session.add(photo)
        db.session.commit()
        return "Photo added. Photo id={}".format(photo.id)
    except Exception as e:
        return(str(e))

def photo_to_s3(in_mem_file, photo_url):
    # Let errors propagate so a failed upload is never saved to the database.
    s3_client.upload_fileobj(in_mem_file, 'trip-blog', photo_url)

def photo_prefix(id_, ida_, idl_):
    return f'trips/{id_}/adventures/{ida_}/locations/{idl_}/'

def upload_photo(request, id_, ida_, idl_, edit=False):
    """Save a photo that the browser already uploaded straight to S3.

    The browser sends the S3 key in the hidden 's3_key' field. If JavaScript
    was unavailable, fall back to the old path (file sent through this app)."""
    subtitle=request.form.get('subtitle')
    location_id=request.form.get('location_id')
    s3_key = request.form.get('s3_key')

    if s3_key:
        if not s3_key.startswith(photo_prefix(id_, ida_, idl_)):
            raise ValueError('Unexpected photo key')
        # Confirms the upload really reached S3 (raises if it didn't).
        s3_client.head_object(Bucket='trip-blog', Key=s3_key)
        photo_url = s3_key
    else:
        user_file=request.files["user_file"]
        photo_url = name_photo(user_file.mimetype, request.form.get('photo_url'), id_, ida_, idl_)
        image=Image.open(user_file)
        format = image.format
        in_mem_file = io.BytesIO()
        for orientation in ExifTags.TAGS.keys():
            if ExifTags.TAGS[orientation]=='Orientation':
                break
        exif = image._getexif() if hasattr(image, '_getexif') else None
        if exif is not None:
            rotation = dict(exif.items()).get(orientation)
            if rotation == 3:
                image=image.rotate(180, expand=True)
            elif rotation == 6:
                image=image.rotate(270, expand=True)
            elif rotation == 8:
                image=image.rotate(90, expand=True)
        image.save(in_mem_file, format=format)
        in_mem_file.seek(0)
        photo_to_s3(in_mem_file, photo_url)

    if not edit:
        photo_to_db(photo_url, subtitle, location_id)
        return redirect(f'/trips/{id_}/adventures/{ida_}/locations/{idl_}')

    return photo_url

def name_photo(mimetype, photo_url, id_, ida_, idl_):
    photo_url = f'trips/{id_}/adventures/{ida_}/locations/{idl_}/{photo_url}_{int(time.time())}'
    if mimetype == 'image/png':
        photo_url += '.png'
    elif mimetype == 'image/jpeg':
        photo_url += '.jpg'

    return photo_url

@app.route("/trips/<id_>/adventures/<ida_>/locations/<idl_>/photos/presign", methods=['POST'])
def presign_photo_upload(id_, ida_, idl_):
    """Give the browser a short-lived URL to PUT one photo directly into S3."""
    if not current_user.is_authenticated:
        return jsonify({'error': 'not logged in'}), 401
    data = request.get_json(force=True)
    content_type = data.get('content_type', '')
    if content_type not in ('image/jpeg', 'image/png'):
        return jsonify({'error': 'Only JPEG and PNG photos are supported'}), 400
    key = name_photo(content_type, data.get('photo_name') or 'photo', id_, ida_, idl_)
    url = s3_accel_client.generate_presigned_url(
        'put_object',
        Params={'Bucket': 'trip-blog', 'Key': key, 'ContentType': content_type},
        ExpiresIn=3600)
    return jsonify({'key': key, 'url': url})

@app.route("/trips/<id_>/adventures/<ida_>/locations/<idl_>/photos/new",methods=['GET', 'POST'])
def add_photo_form(id_, ida_, idl_):
    if not current_user.is_authenticated:
        return redirect('/trips')
    location = Location.query.filter_by(id=idl_).first()
    location = location.__dict__
    if request.method == 'POST':
        photo_url = upload_photo(request, id_, ida_, idl_)

    return render_template("photos/new.html", trip_id=id_, adventure_id=ida_,
                           location_id=idl_, location_name=location['name'])

def delete_photo(photo_url):
    s3_resource.Object('trip-blog', photo_url).delete()


@app.route("/trips/<id_>/adventures/<ida_>/locations/<idl_>/photos/<idp_>/edit", methods=['GET', 'POST'])
def edit_photo_form(id_, ida_, idl_, idp_):
    if not current_user.is_authenticated:
        return redirect('/trips')
    if request.method == 'POST':
        subtitle=request.form.get('subtitle')
        file_attached = bool(request.form.get('s3_key'))
        user_file = request.files.get('user_file')
        if not file_attached and user_file and user_file.filename:
            file_attached = True
        photo=Photo.query.filter_by(id=idp_).first()
        if file_attached:
            purl = upload_photo(request, id_, ida_, idl_, edit=True)
            delete_photo(photo.photo_url)
            photo.photo_url=purl
            photo.subtitle=subtitle
            db.session.commit()
            return redirect(f'/trips/{id_}/adventures/{ida_}')
        else:
            photo.subtitle=subtitle
            db.session.commit()
            return redirect(f'/trips/{id_}/adventures/{ida_}')
    else:
        try:
            photo=Photo.query.filter_by(id=idp_).first()
            photo = photo.__dict__#[x.serialize() for x in trip]
            return render_template("photos/edit.html", photo=photo)#jsonify(trip.serialize())#, jsonify([e.serialize() for e in adventure])
        except Exception as e:
    	    return(str(e))

    return render_template("locations/new.html")

@app.route("/trips/new",methods=['GET', 'POST'])
def add_trip_form():
    if not current_user.is_authenticated:
        return redirect('/trips')
    if request.method == 'POST':
        name=request.form.get('name')
        photo_url=request.form.get('photo_url')
        published=request.form.get('published')
        try:
            trip=Trip(
                name=name,
                photo_url=photo_url,
                published=published
            )
            db.session.add(trip)
            db.session.commit()
            return "Trip added. trip id={}".format(trip.id)
        except Exception as e:
            return(str(e))
    return render_template("trips/new.html")

@app.route("/trips/<id_>/edit", methods=['GET', 'POST'])
def edit_trip_form(id_):
    if not current_user.is_authenticated:
        return redirect('/trips')
    if request.method == 'POST':
        name=request.form.get('name')
        published=request.form.get('published')
        trip=Trip.query.filter_by(id=id_).first()
        try:
            trip.name=name
            trip.published=published
            db.session.commit()
            return "Trip modified. trip id={}".format(trip.id)
        except Exception as e:
            return(str(e))
    else:
        try:
            trip=Trip.query.filter_by(id=id_).first()
            trip = trip.__dict__#[x.serialize() for x in trip]
            if trip['photo_url']:
                trip['photo_url'] = download_image(s3_client, trip['photo_url'])
            return render_template("trips/edit.html", trip=trip)#jsonify(trip.serialize())#, jsonify([e.serialize() for e in adventure])
        except Exception as e:
    	    return(str(e))

    return render_template("trips/new.html")

@app.route("/trips")
def trips_redirect():
    return get_all()

@app.route("/")
def get_all():
    try:
        trips=Trip.query.order_by(Trip.published.desc(), Trip.id.desc()).all()
        trips = [x.serialize() for x in trips]
        for ix, trip in enumerate(trips):
            if trips[ix]['photo_url']:
                trips[ix]['photo_url'] = download_image(s3_client, trips[ix]['photo_url'])
        return render_template("trips/index.html", trips=trips, current_user=current_user)
    except Exception as e:
	    return(str(e))

    # return render_template("trips/index.html", trips=trip, photos=photos)

@app.route("/trips/<id_>")
def get_by_id(id_):
    try:
        trip=Trip.query.filter_by(id=id_).first()
        trip = trip.__dict__#[x.serialize() for x in trip]
        if trip['photo_url']:
            trip['photo_url'] = download_image(s3_client, trip['photo_url'])
        adventures=Adventure.query.filter_by(trip_id=id_).order_by(Adventure.published.asc()).all()
        adventures = [x.serialize() for x in adventures]
        return render_template("trips/show.html", trip=trip, adventures=adventures)#jsonify(trip.serialize())#, jsonify([e.serialize() for e in adventure])
    except Exception as e:
	    return(str(e))

@app.route("/trips/<id_>/adventures/<ida_>/edit", methods=['GET', 'POST'])
def edit_adventure_form(id_, ida_):
    if not current_user.is_authenticated:
        return redirect('/trips')
    if request.method == 'POST':
        name=request.form.get('name')
        summary=request.form.get('summary')
        published=request.form.get('published')
        adventure=Adventure.query.filter_by(id=ida_).first()
        try:
            adventure.name=name
            adventure.published=published
            adventure.summary=summary
            db.session.commit()
            return redirect(f'/trips/{id_}/adventures/{adventure.id}')
        except Exception as e:
            return(str(e))
    else:
        try:
            adventure=Adventure.query.filter_by(id=ida_).first()
            adventure = adventure.__dict__#[x.serialize() for x in trip]
            return render_template("adventures/edit.html", trip=id_, adventure=adventure)#jsonify(trip.serialize())#, jsonify([e.serialize() for e in adventure])
        except Exception as e:
    	    return(str(e))

    return render_template("adventures/new.html")


@app.route("/trips/<id_>/adventures/<ida_>/locations/<idl_>/edit", methods=['GET', 'POST'])
def edit_location_form(id_, ida_, idl_):
    if not current_user.is_authenticated:
        return redirect('/trips')
    if request.method == 'POST':
        name=request.form.get('name')
        summary=request.form.get('summary')
        visit_time=request.form.get('visit_time')
        location=Location.query.filter_by(id=idl_).first()
        try:
            location.name=name
            location.visit_time=visit_time
            location.summary=summary
            db.session.commit()
            return redirect(f'/trips/{id_}/adventures/{ida_}')
        except Exception as e:
            return(str(e))
    else:
        try:
            location=Location.query.filter_by(id=idl_).first()
            location = location.__dict__#[x.serialize() for x in trip]
            return render_template("locations/edit.html", trip=id_, location=location)#jsonify(trip.serialize())#, jsonify([e.serialize() for e in adventure])
        except Exception as e:
    	    return(str(e))

    return render_template("locations/new.html")


@app.route("/trips/<id_>/adventures/<ida_>")
def get_adventure(id_, ida_):
    try:
        trip=Trip.query.filter_by(id=id_).first()
        trip = trip.__dict__
        adventure=Adventure.query.filter_by(id=ida_).first()
        adventure=adventure.__dict__

        adventures = Adventure.query.filter_by(trip_id=id_).order_by(Adventure.published.asc())
        adventures = [x.serialize() for x in adventures]
        adventure_ids = []
        for a in adventures:
            adventure_ids.append(a['id'])
        adventure_seq = adventure_ids.index(int(ida_))
        previous_adventure_id = None
        next_adventure_id = None
        if adventure_seq > 0:
            previous_adventure_id = adventure_ids[adventure_seq - 1]
        if adventure_seq + 1 < len(adventure_ids):
            next_adventure_id = adventure_ids[adventure_seq + 1]

        locations=(Location.query
                           .filter_by(adventure_id=ida_)
                           .order_by(Location.visit_time.asc()))
        locations = [x.serialize() for x in locations]
        photos = (db.session.query(Photo)
                            .join(Location, Photo.location_id==Location.id)
                            .order_by(Photo.id.asc())
                            .all())
        photos = [x.serialize() for x in photos]
        loc_photos = {}
        for photo in photos:
            loc_photos.setdefault(photo['location_id'], {'subtitles': [],
                                                         'photo_urls': [],
                                                         'photo_ids': []})
            loc_photos[photo['location_id']]['subtitles'].append(photo['subtitle'])
            loc_photos[photo['location_id']]['photo_ids'].append(photo['id'])
            photo_url = download_image(s3_client, photo['photo_url'])
            loc_photos[photo['location_id']]['photo_urls'].append(photo_url)

        for ix, location in enumerate(locations):
            locations[ix]['photos'] = []
            if location['id'] in loc_photos:
                for subtitle, photo_url, photo_id in zip(loc_photos[location['id']]['subtitles'],
                                                         loc_photos[location['id']]['photo_urls'],
                                                         loc_photos[location['id']]['photo_ids']):
                    locations[ix]['photos'].append({'subtitle': subtitle,
                                                    'photo_url': photo_url,
                                                    'photo_id': photo_id})
        return render_template("adventures/show.html", trip_id=id_, trip=trip, adventure=adventure,
                               locations=locations, photos=loc_photos, next_adventure_id=next_adventure_id,
                               previous_adventure_id=previous_adventure_id)
    except Exception as e:
	    return(str(e))

@app.route('/admin/users/logout')
def logout():
    logout_user()
    return redirect('/trips')


@app.route("/admin/users/new",methods=['GET', 'POST'])
def add_user_form():
    if request.method == 'POST':
        user_name=request.form.get('user_name')
        password=request.form.get('password')
        try:
            user=User(
                user_name=user_name,
                password=password
            )
            db.session.add(user)
            db.session.commit()
            return "User added. user id={}".format(user.id)
        except Exception as e:
            return(str(e))
    return render_template("/admin/users/new.html")


@app.route("/admin/users/login",methods=['GET', 'POST'])
def user_login_form():
    if request.method == 'POST':
        user_name=request.form.get('user_name')
        password=request.form.get('password')
        user = User.query.filter_by(user_name=user_name).first()
        if user is None or not user.check_password(password):
            return 'wrong'
        else:
            login_user(user)
            return redirect('/trips')
    return render_template("/admin/users/new.html")
